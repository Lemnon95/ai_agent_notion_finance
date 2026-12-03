# FinanceGuardian: Budget, Regole E Analisi Nel Bot

**Data:** 2026-11-27
**Stato (2026-12-01):** design concordato e rivisto. Phase 1 implementata (passi 1–9 in `main`). Stato del lavoro e prossimi passi:
[`CHECKPOINT.md`](CHECKPOINT.md).

## Origine

L'utente ha proposto "FinanceGuardian", una specifica ampia per un sistema di controllo delle
finanze personali: regole di budget, analisi, consulente AI, notifiche, dashboard. La specifica
originale non e salvata nel repository; questo documento ne raccoglie la versione ridotta e
concordata.

Idea di fondo, che resta valida: non basta sapere dove sono finiti i soldi, il sistema deve
aiutare a decidere *mentre* si spende. I calcoli sono deterministici; l'AI interpreta e
suggerisce, non calcola.

## Visione Del Prodotto

Un solo bot Telegram, quello esistente, con in piu un "controllore" che legge le spese da Notion
e dice come si sta andando.

**1. Feedback a ogni spesa registrata** (novita principale):

```
Tu:   glovo 22 euro revolut
Bot:  ✅ Glovo — 22,00 € — Revolut — Eating Out
      🛵 Delivery: 3 / 2 ordini — ❌ superato
```

**2. Stato del mese su richiesta:**

```
Tu:   /budget
Bot:  Novembre 2026 (al 20)
      ⚠️ Cibo fuori casa    134 € / 150 €
      ❌ Delivery           3 / 2 ordini
      ✅ AI e abbonamenti    48 € / 70 €
      ✅ Barbiere           1 / 2 visite
      ⏳ Risparmio          250 € / 300 € (si valuta a fine mese)
```

**3. Report mensile riconciliato:**

```
Tu:   /report 2026-11
Bot:  Uscite lorde      3.540 €
       − trasferimenti  1.800 €
       − poker             50 €
       − rettifiche        40 €   ⚠️ senza causale
      = Spese effettive 1.650 €
```

Tutti gli importi in questo documento sono inventati.

**4. Poi: consigli AI** (Phase 3). L'LLM riceve solo il report strutturato e aggregato e propone
azioni; una proposta accettata diventa una regola.

```
Bot:  💡 Cibo fuori casa e il budget piu sforato (+30 €).
      3 dei 7 pasti fuori sono delivery il venerdi sera.
      Proposta: "max 1 delivery a settimana" → ~25 €/mese.
      [Accetta] [Ignora]
```

**5. Poi: avvisi automatici** (Phase 2): rinnovi abbonamenti, report settimanale. Dipendono
dall'hosting.

**6. Poi: dashboard visiva come Telegram Mini App** (Phase 4), al posto di una web app separata.

## Decisioni Prese

Concordate con l'approvazione della visione:

| Decisione | Motivo |
|---|---|
| Stesso repository e stesso bot, non un progetto nuovo | Notion, tassonomia runtime e Telegram sono gia qui; il bot scrive, il nuovo modulo legge |
| Notion resta l'unica fonte dati; niente DB locale nell'MVP | Poche centinaia di movimenti al mese: rileggere il periodo da Notion costa pochi secondi ed e idempotente per costruzione. Evita sync incrementale, cancellazioni, riconciliazione, migrazioni |
| Calcoli solo nel codice, mai nell'LLM | Riproducibili e testabili |
| Regole in un file di configurazione, non nel codice | Cambiare un limite = cambiare un numero |
| Telegram e l'interfaccia; niente CLI dedicata ne web app | Gia in uso sullo smartphone; per lo sviluppo basta uno script in `scripts/` con target `make` |
| Dashboard futura come Telegram Mini App | Autenticazione gratis tramite `initData` firmato da Telegram; un solo canale |
| Il DB `Months` di Notion non viene usato per i calcoli | Puo non essere aggiornato; i totali si ricalcolano dalle transazioni |

Scartato dalla specifica originale, perche prematuro per un singolo utente: FastAPI, React,
SQLAlchemy/Alembic, Typer, uv (il repo usa pip-tools), Docker, APScheduler, pandas (peggiora il
problema dei 250 MB su Lambda), una tassonomia parallela di ~25 categorie con pipeline di
classificazione a 7 livelli.

## Architettura Del Motore

Aggiornata il 2026-11-30 dopo la revisione Codex. Dove questa sezione e le "Decisioni Del
2026-11-30" divergono da testi piu vecchi, **prevalgono queste**.

### Struttura

```
app/
  (lato scrittura esistente)
  notion_gateway.py   query_transactions(start, end)   # fatto: sola lettura, paginata
                      update_categories(...)           # fatto: per lo script di revisione
  analysis/           # puro: niente I/O, niente LLM
    records.py        # StoredTx (spostato da app/models.py)
    ledger.py         # assegnazione del tipo + anomalie
    rules.py          # modelli delle regole + evaluate()
    report.py         # MonthReport strutturato
config/finance_rules.example.toml   # committato, valori inventati
config/finance_rules.toml           # reale, in .gitignore (valori e parole chiave personali)
```

`tomllib` e in stdlib: zero dipendenze nuove. Il gateway importa da `app/analysis/`, mai il
contrario. Il motore restituisce oggetti strutturati e serializzabili (`MonthReport`), mai testo
gia formattato: Telegram, l'LLM e la futura Mini App leggono lo stesso oggetto.

### Tipi Del Ledger E Precedenza

Ogni riga riceve **esattamente un tipo**. Si applica la **prima** regola che corrisponde:

| # | Condizione | Tipo | Entra nei totali effettivi? |
|---|---|---|---|
| 1 | `Amount` mancante o non valido (non finito, <= 0, >= `MAX_AMOUNT` = 1E+30 in `app/analysis/ledger.py`), oppure `Outcome` e `Income` entrambi valorizzati (XOR violato) | `unclassified` | no (anomalia) |
| 2 | Categoria `Apparamento` (in `Outcome` o `Income`) | `adjustment` | no (totale mostrato a parte) |
| 3 | Categoria `Poker` | `poker` | no (muove il bankroll) |
| 4 | Collegata a una busta di accantonamento attiva (parole chiave, data dopo la data saldo; solo con `[envelopes]` nel TOML) | `sinking` | no (muove la busta) |
| 5 | Categoria o account in `legacy_categories` / `legacy_accounts` (es. `Risparmio`), **anche se la riga ha un account** | `legacy` | no |
| 6 | Categoria in `transfer_categories` (es. `Prelievo`) | `transfer` | no |
| 7 | Altre categorie `Outcome` | `expense` | si, spese effettive |
| 8 | Altre categorie `Income` (interessi inclusi) | `income` | si, entrate effettive |
| 9 | Nessuna categoria | `unclassified` | no (anomalia) |

Note:

- `legacy` e `transfer` hanno lo stesso effetto sui totali (fuori da spese ed entrate effettive):
  la distinzione serve solo al report.
- Un trasferimento a una sola gamba (nessuna riga opposta con stesso importo, data ±1 giorno e
  almeno una categoria di trasferimento comune) resta `transfer` ma compare tra le anomalie.
  L'abbinamento e uno a uno e deterministico (blocco `report-edge-cases`, sezione "Casi Rari Del
  Report"): prima il massimo di righe del mese abbinate, poi il massimo di righe abbinate, poi la
  data piu vicina, poi l'ordine (data, `page_id`); funziona anche con piu categorie di trasferimento
  sulla stessa riga.
- Importi mancanti, non positivi o non finiti → `unclassified` con anomalia, fuori dai totali.
  Ogni riga e arrotondata al centesimo prima di sommare. Righe `legacy` senza account non sono
  anomalia (il vecchio sistema non aveva account); righe senza data restano nel registro con
  anomalia ma fuori dai totali.
- Relation non risolte (`StoredTx.unresolved_relations`): il tipo si calcola sui titoli risolti e la
  riga compare tra le anomalie del ledger; se la riga entra nei conti del report, il report e
  `UNKNOWN` con dati incompleti (vedi "Integrita Del Report").
- Nessun account: il tipo si calcola normalmente, la riga compare tra le anomalie.
- Il tipo `savings` delle prime bozze **non esiste piu**: il risparmio e un flusso calcolato, vedi
  "Risparmio Libero".

### Righe Senza Data

`query_transactions(start, end)` di default le esclude (non rientrano nel filtro per data). Il
report del mese usa la chiamata di default per tutti i totali, poi conta a parte le righe senza
data con una query dedicata (`include_undated=True` su un intervallo vuoto oppure un metodo
apposito) e le mostra come anomalia "N righe senza data", **senza attribuirle al mese**. Il bot
salva solo date senza orario; righe con orario inserite a mano vengono convertite a `Europe/Rome`.
Il filtro di Notion su una data con orario puo usare il confine UTC (le 00:30 dell'1/1 a Roma sono
ancora il 31/12 in UTC): `query_transactions` chiede a Notion dal giorno prima di `start` e applica
i confini esatti sulla data locale, per tutte le letture di un periodo (report, `/budget`, riga di
stato, `/accantonamenti`). La fine non serve allargarla: Roma e avanti rispetto a UTC.

### Regole

Tre tipi per l'MVP:

- `spending_limit`: somma degli importi filtrati ≤ limite;
- `count_limit`: numero di transazioni filtrate ≤ limite;
- `minimum_savings`: obiettivo minimo sul flusso dei risparmi liberi, valutato a fine periodo.

Fonti dei limiti:

- **Limite di una categoria** → solo la property `Budget` della categoria `Outcome` in Notion,
  esclusi `ignore_budget_categories` (`Wants`, `Needs`, `Savings`) e le categorie legacy. Mai
  duplicato nel TOML.
- **Limite su un tag** (es. DeepSeek, sottoinsieme di una categoria) → `spending_limit` nel TOML
  con filtro per tag. Ammesso: non e un limite di categoria.
- **Conteggi** (delivery, barbiere) → `count_limit` nel TOML.
- **Esclusioni** dal budget di una categoria (es. piano telefonico da `Subscriptions`) → TOML,
  per tag.
- **Obiettivi di risparmio** (mensile e annuale) → TOML, sezione `[savings]`.

Stati: `OK`, `WARNING` (soglia, es. 80%), `LIMIT_REACHED`, `VIOLATED`, `PENDING` (obiettivo minimo
a periodo non concluso), `UNKNOWN` (dati mancanti o errore Notion), `DISABLED`.

Precisazioni del passo 5 (2026-11-30, dopo la review Codex):

- Le regole di limite contano solo le righe `expense`; un filtro richiede tutte le condizioni non
  vuote; un filtro vuoto e rifiutato.
- Nel TOML uno `spending_limit` deve filtrare almeno un tag: i limiti di sola categoria vengono
  solo dalla property `Budget` di Notion. Prefissi di id riservati: `budget:` e `savings:`.
- `Budget` = 0 e un limite valido ("non spendere"); un valore negativo, non numerico/non finito o
  ambiguo (categoria duplicata con budget diversi o con e senza budget) e un errore. Una
  categoria con `Budget` vuoto non ha regola; la **colonna** `Budget` mancante o di tipo diverso
  da `number` nel DB `Outcome` e un errore di schema (dal 2026-12-02, vedi "Integrita Del
  Report").
- Le `budget_exclusions` valgono solo per i budget di categoria di Notion e solo per le righe che
  hanno la categoria esclusa.
- `[classification] transfer_categories` e obbligatorio; nomi vuoti rifiutati.
- Soglia `WARNING` fissa all'80%, non configurabile.

Anomalie (apparamenti, righe non classificate, senza account, senza data, trasferimenti a una
gamba, relation non risolte, probabile poker non etichettato) non sono regole: sono controlli che
compaiono nel report.

### Tag E Parole Chiave

Due usi distinti, in sezioni diverse del TOML:

- `[tags]`: parole chiave sul `Name` che **producono tag** usati come filtri delle regole
  (delivery, DeepSeek, barbiere, piano telefonico).
- `[checks]`: parole chiave che **segnalano soltanto** una possibile etichetta mancante (es. nomi
  dei siti di poker senza categoria `Poker`). Non cambiano mai il tipo di una riga.

Esempio di configurazione (`config/finance_rules.example.toml`, **valori inventati**; i valori
reali stanno in `config/finance_rules.toml`, non committato):

```toml
[classification]
transfer_categories      = ["Prelievo"]
legacy_categories        = ["Risparmio"]
legacy_accounts          = ["Risparmio"]
ignore_budget_categories = ["Wants", "Needs", "Savings"]

[tags]
delivery        = ["deliveroo", "glovo", "just eat"]
deepseek        = ["deepseek"]
barbiere        = ["barbiere"]
piano_telefono  = ["operatore telefonico"]

[checks]
poker_hints = ["sito poker", "torneo"]

[savings]
monthly_goal = "300.00"
annual_goal  = "3600.00"

[[rules]]
id = "delivery"
name = "Delivery"
type = "count_limit"
filter = { tags_any = ["delivery"] }
limit = 3

[[rules]]
id = "deepseek"
name = "Crediti DeepSeek"
type = "spending_limit"
filter = { tags_any = ["deepseek"] }
limit = "15.00"

[[budget_exclusions]]
category = "Subscriptions"
tags_any = ["piano_telefono"]
```

### Regole Iniziali Dell'Utente

Quali regole esistono e da dove prendono il limite. I **valori reali** stanno nel TOML non
committato e nel file locale [`docs/private/user-finance-context.md`](private/user-finance-context.md).

| Regola | Tipo | Fonte del limite |
|---|---|---|
| Cibo fuori casa (`Eating Out and Takeway`) | `spending_limit` | `Budget` Notion |
| `Casa`, `Vestiario` (separati) | `spending_limit` | `Budget` Notion |
| AI e abbonamenti (`Subscriptions`, escluso piano telefonico) | `spending_limit` | `Budget` Notion + esclusione TOML |
| `Barbiere` | `spending_limit` + `count_limit` | `Budget` Notion + TOML |
| Delivery | `count_limit` | TOML, tag |
| Crediti DeepSeek | `spending_limit` | TOML, tag |
| Risparmio libero mensile e annuale | `minimum_savings` | TOML `[savings]` |

L'iniziale "Casa e abbigliamento" combinato era un requisito sbagliato: sostituito da due budget
separati. L'obiettivo di risparmio **non** usa piu il `Budget` delle categorie di risparmio, che
sono legacy.

## Invarianti Contabili Da Testare

1. **Ogni riga ha un solo tipo**, e la somma per tipo ridà il totale lordo.
2. Importi convertiti in `Decimal(str(x))` appena letti da Notion; arrotondamento `ROUND_HALF_UP`.
3. Totali calcolati dal registro delle transazioni, mai sommando i risultati delle regole: le
   regole sovrapposte (DeepSeek dentro AI) non producono doppi conteggi.
4. I trasferimenti interni non entrano nelle spese effettive.
5. Righe non classificate o ambigue mostrate nel report, mai scartate in silenzio.
6. Errore o indisponibilita di Notion, dati non validi, righe con relation non risolte o errore
   del motore → stato `UNKNOWN` con il motivo, mai `OK`.
7. Confini di periodo: date Notion trattate come date locali `Europe/Rome`; l'ultimo giorno del
   mese e incluso.
8. Stesso input → stesso output.

### Esempio Di Riconciliazione (Numeri Inventati)

Il test di regressione principale verifica che il report si riconcili con i totali lordi:

```
Uscite lorde 3.540,00 = trasferimenti 1.800,00 + spese effettive 1.650,00
                        + poker 50,00 + rettifica 40,00
Entrate lorde 3.700,00 = trasferimenti 1.800,00 + entrate effettive 1.900,00
```

Esito atteso delle regole sullo stesso mese inventato: cibo fuori 180,00/150 ❌, casa
80,00/100 ✅, vestiario 45,00/50 ⚠️, delivery 3/2 ❌, AI e abbonamenti 55,00/70 ✅, DeepSeek 12,00/10 ❌,
barbiere 1/2 visite ✅ (20,00/40 ✅), rettifica 40,00 ⚠️. La fixture deve mescolare regole
rispettate e violate, trasferimenti a due righe e transazioni con piu categorie.

**Niente dati finanziari reali nel repository**, anche se privato: ne documenti ne fixture. Le
nuove fixture sono sintetiche; eccezione concordata con l'utente il 2026-11-30:
`tests/fixtures/transaction_regressions.json` (preesistente, derivata da righe reali) resta com'e. L'utente ha un'analisi reale di novembre 2026 che si
riconcilia; puo servire a verificare a mano l'output di `scripts/month_check.py`, ma resta fuori
dal repo.

## Decisioni Del 2026-11-30

- **Classificazione fine: entrambe.** Categorie Notion dove la distinzione cambia il tipo della
  riga (`Poker`, `Apparamento`), tag a parole chiave sul `Name` per i filtri delle regole
  (delivery, DeepSeek). Vedi "Tag E Parole Chiave".
- **Risparmio: flusso mensile dei risparmi liberi** (sostituisce la "misura netta sui conti di
  risparmio" decisa prima nella stessa giornata). Vedi "Accantonamenti (Buste Virtuali)".
- **Poker: categoria Notion `Poker`** (in `Outcome` e in `Income`), che sostituisce la prima idea
  delle parole chiave. Principio generale: **l'LLM classifica al salvataggio, il motore legge le
  etichette**. L'LLM sceglie gia le categorie dalla tassonomia Notion, quindi riconosce bene casi
  eterogenei (depositi e prelievi dai siti, tornei) senza regole fragili; il motore resta
  deterministico perche legge solo la categoria salvata. Nessuna classificazione LLM durante il
  report (non ripetibile, costosa, dipende dalla disponibilita del modello). Deposito su un sito =
  `Outcome = Poker`, prelievo/vincita = `Income = Poker`. **`Poker` vale solo per il gioco
  online**: partite e tornei dal vivo sono sempre `Wants, Fun` in uscita e `Other Income` in
  entrata (decisione dell'utente del 2026-11-30), e non muovono il bankroll. Le parole chiave (nomi
  dei siti) servono solo da controllo: una riga sospetta senza `Poker` compare nel report come
  "probabile poker non etichettato", escluse le parole di `[checks] review_exclude` (partite dal
  vivo, corsi di studio). Le righe storiche si etichettano una volta con uno script: proposte
  deterministiche (non LLM, scelta del 2026-11-30 per costo e ripetibilita), l'utente approva riga
  per riga in un CSV, poi si scrive.
- **Rettifiche: categoria Notion `Apparamento`** (in `Outcome` e in `Income`), stesso schema del
  poker: l'LLM la sceglie al salvataggio, il motore la mappa sul tipo `adjustment` (fuori da
  budget e spese effettive) e il report mostra il totale del mese come indicatore di precisione
  del tracciamento. "Apparamento" e il termine che l'utente usa per allineare Notion al saldo
  reale di un conto: e senza causale per definizione. Le righe storiche si correggono con lo
  stesso script di revisione del poker (eccezioni note nel file locale, vedi sotto). **Direzione
  non indicata** (es. "apparamento hype 5 euro"): il bot non salva e chiede se i soldi sono
  entrati o usciti, come gia fa quando manca l'account; "+5", "-5", "entrati", "usciti" bastano.
- **Righe senza data**: compaiono nel report come anomalia, mai scartate in silenzio (vedi
  "Righe Senza Data").
- **Budget per categoria dalla property Notion `Budget`** (proposta dell'utente, da dettagliare):
  vedi sotto.

### Budget Gia Presenti In Notion (Rilevato Il 2026-11-30)

Il DB `Outcome` ha gia: `Budget` (number, euro), `Spent This Month` (rollup sulle transazioni del
mese corrente), `Budget Label` e `Label` (formule di visualizzazione). Il DB `Income` non ha
`Budget`.

`Budget` e valorizzato solo su alcune categorie; l'elenco aggiornato si legge da Notion.

Conseguenze:

- Una categoria con `Budget` diventa una regola `spending_limit` mensile, senza duplicarla nel TOML:
  il limite si cambia da Notion, coerente con "la tassonomia viene da Notion".
- `Spent This Month` copre solo il mese corrente e dipende da una formula Notion: non si usa per i
  calcoli (stessa decisione del DB `Months`), al massimo come controllo incrociato.
- Le categorie e il conto `Risparmio` (e altre categorie di risparmio storiche) sono il **vecchio
  sistema** e non si usano piu. Il loro `Budget` non viene valutato; l'obiettivo di risparmio
  segue il modello delle buste. Le righe storiche `Income = Risparmio` senza `Account` vanno
  riconosciute come tipo a parte (legacy), non come entrate.
- I budget delle macro-categorie (`Wants`, `Needs`) **non vengono valutati** (decisione utente):
  il TOML elenca le categorie da ignorare.
- Il TOML resta per cio che una property per categoria non esprime: vedi "Regole" e "Tag E Parole
  Chiave".

## Accantonamenti (Buste Virtuali)

Concordato il 2026-11-30, rivisto con una revisione indipendente. Implementato al passo 9
(2026-12-01): vedi "Decisioni Del Passo 9" in fondo alla sezione.

### Situazione

L'utente tiene quasi tutta la liquidita su un conto centrale e ne divide mentalmente il saldo in
risparmi liberi, bankroll poker e accantonamenti (spese ricorrenti con quota mensile e, di solito,
una scadenza). Oggi la ripartizione e testo libero in una pagina Notion riconciliata a mano.
Dettagli reali (conti, buste, pagina Notion) nel file locale non committato
[`docs/private/user-finance-context.md`](private/user-finance-context.md).

### Modello

Una **busta** e una parte virtuale del saldo. Nuovo DB Notion `Accantonamenti`:

| Property | Tipo | Note |
|---|---|---|
| `Name` | title | |
| `Tipo` | select: `accantonamento` / `bankroll` | il bankroll poker sta nello stesso DB |
| `Saldo iniziale` | number € | valore al ribasamento |
| `Data saldo iniziale` | date | data del ribasamento |
| `Importo previsto` | number €, opzionale | spesa attesa alla scadenza |
| `Scadenza` | date, opzionale | |
| `Periodicita (mesi)` | number, opzionale | es. 12; al ribasamento Scadenza += Periodicita |
| `Quota manuale` | number €, opzionale | solo per buste senza scadenza (condominio) |
| `Quota mensile` | formula | solo visualizzazione, vedi sotto |
| `Parole chiave` | text | abbinate al `Name` delle transazioni, a parole intere |
| `Attivo` | checkbox | falso = riga ignorata (creata per errore) |
| `Chiusa il` | date, opzionale | fine del ciclo; vuota = ciclo in corso (dal 2026-12-02) |

**Quote:** non si registrano come transazioni. Il motore matura una quota per ogni mese
successivo al mese di `Data saldo iniziale`, fino al mese di `Scadenza` incluso, poi si ferma e
segnala la busta "da ribasare". La quota e fissa per ciclo:

```
quota = Quota manuale, se Scadenza e vuota
quota = max(0, ceil_cent((Importo previsto − Saldo iniziale) / mesi(Data saldo iniziale → Scadenza)))
# ceil_cent = arrotondamento per eccesso al centesimo (scelta dell'utente del 2026-11-30)
```

La formula Notion mostra lo stesso valore, ma il motore lo ricalcola nel codice e non legge le
formule (stessa regola di `Spent This Month`). Una formula che ricalcolasse ogni mese sul saldo
attuale sarebbe circolare e instabile: scartata.

**Pagamenti:** restano transazioni normali (`Outcome`, conto da cui si paga). Una riga collegata a
una busta (parole chiave, o in futuro una relation facoltativa `Accantonamento` come correzione
manuale) ha tipo `sinking`: compare nel report, non pesa su budget di categoria ne sul risparmio,
riduce la busta. Una riga `Income` collegata (rimborso) la aumenta. Se la busta non basta va in
negativo e il report la segnala "scoperta": niente righe divise in due tipi (invariante 1).

**Saldo busta** = Saldo iniziale + quote maturate − righe `Outcome` collegate + righe `Income`
collegate (rimborsi), contando solo le righe con data **strettamente successiva** a `Data saldo
iniziale`. Il saldo iniziale e il saldo a fine giornata del ribasamento: i movimenti di quel giorno
si considerano gia inclusi, anche se sono piu di uno. Per questo si ribasa a fine giornata, dopo
aver registrato i pagamenti del giorno.

**Ribasamento:** unica operazione di ciclo di vita. Dal 2026-12-02 si chiude la riga del ciclo in
corso (`Chiusa il` := oggi) e se ne crea una nuova con lo stesso nome: Saldo iniziale := saldo
calcolato oggi, Data := oggi, eventuale nuova Scadenza/Importo (vedi "Cicli Delle Buste"). Serve
dopo il pagamento a scadenza, per cambiare quota, correggere un errore, spostare soldi tra buste o
ricaricare il bankroll. Lo storico sta nelle righe chiuse; nessun DB di movimenti tra buste.

**Bankroll poker:** busta di `Tipo = bankroll`, senza quota ne scadenza. Saldo = Saldo iniziale +
righe con `Income = Poker` − righe con `Outcome = Poker`, con data strettamente successiva al
ribasamento. Il saldo sui siti non e
tracciato in Notion: il bankroll misura la parte sui conti.

### Risparmio Libero

- **Flusso del mese** (confrontato con l'obiettivo mensile del TOML) = entrate effettive − spese
  effettive − somma delle quote maturate nel mese. Esclusi: trasferimenti, righe `poker`, righe `sinking`, legacy.
- Gli interessi del conto centrale sono entrate effettive e vanno ai liberi.
- Lo stipendio conta nel mese in cui arriva, per scelta dell'utente.
- Le riallocazioni (ribasamenti che spostano soldi tra buste e liberi) non entrano nell'obiettivo.
  **Non implementata** (proposta da decidere): una riga separata del report per le riallocazioni.
  Oggi il report mostra per ciclo quote, pagamenti, rimborsi e saldi; il risparmio libero usa
  entrate, spese effettive e quote.
- **Stock dei liberi** = liquidita reale totale − bankroll − buste. Non si memorizza. Il controllo
  di quadratura e sulla liquidita di **tutti** i conti (non solo quello centrale, per i soldi in
  transito verso i conti di spesa): stock dei liberi ≥ 0 e variazione reale tra due istantanee ≈
  flusso calcolato. **Quadratura non implementata.**

### Risparmi Liberi Sul Conto Centrale (2026-12-03)

Implementazione dello stock limitata al conto centrale, decisa con l'utente dopo un brainstorming
fra due pareri indipendenti (Codex Sol e un agente Claude). Mostrata in `/accantonamenti`, dopo le
buste:

```
💶 Risparmi liberi su <conto>
Saldo del conto: …
− Buste: …
− Bankroll: …
= Risparmi liberi: …
```

- **Configurazione**: `[free_savings] account = "<titolo del conto nel DB Accounts>"` nel TOML
  locale. Senza la sezione (o senza `[envelopes]`) il blocco non compare.
- **Saldo del conto** (`app/analysis/free_savings.py`, `account_balance`): `Starting Balance` del
  conto + righe con sola `Income` − righe con sola `Outcome`, di **ogni** tipo del ledger
  (trasferimenti, rettifiche, poker compresi): e la regola di `Current Balance` in Notion (vedi
  [`notion-schema.md`](notion-schema.md#accounts)), ricalcolata dal bot perche il motore non legge
  formule e rollup e perche la lettura via API dei rollup su molte righe puo essere incompleta.
  Differenze volute: le righe con **data futura** non contano (il saldo e "a oggi") e sono indicate
  a parte; le righe **senza data** contano come in Notion e sono indicate a parte.
- **Righe non valide** del conto fino a oggi (entrata e uscita insieme, nessuna categoria, importo
  mancante o non valido, relation non risolte, piu conti sulla stessa riga): liberi sconosciuti con
  l'elenco delle righe da correggere, mai un numero parziale.
- **Cosa si sottrae**: i cicli in corso a oggi con la quota del mese gia maturata (gli stessi
  mostrati sopra). Le buste e il bankroll con **saldo negativo contano zero** e sono segnalati
  ("scoperta: contata 0"): sottrarre un saldo negativo gonfierebbe i liberi, perche il pagamento e
  gia uscito dal conto. Il bankroll si sottrae per intero: misura gia solo la parte sui conti.
- **Soldi in transito** su altri conti (pagamenti di buste e depositi poker partono spesso da un
  conto di spesa): non contati; il messaggio lo dice sempre. Per un periodo breve i liberi possono
  risultare piu alti.
- **Errori**: un problema del conto (non trovato, duplicato, `Starting Balance` non numerico,
  Notion irraggiungibile) mostra il motivo ma lascia visibili le buste; un problema delle buste
  nasconde i liberi. Liberi negativi: avviso "buste e bankroll superano il saldo del conto".
- **Non fatto, per scelta**: nessuna scrittura in Notion (saldi nelle buste o formula nel DB
  `Accounts`: il numero resterebbe fermo all'ultima scrittura e il DB buste e solo letto); niente
  report mensile e riga di stato. **Proposta per dopo**: DB "Istantanee" scritto su comando (data,
  saldo, buste, bankroll, liberi), base per la quadratura e sostituto della pagina di ripartizione
  scritta a mano.

### Decisioni Del Passo 9 (2026-12-01)

- **Configurazione**: `[envelopes] database_id = "..."` nel TOML locale (nell'esempio committato
  solo un segnaposto commentato). Senza la sezione le buste sono disattivate e tutto funziona come
  prima.
- **Lettura**: `NotionGateway.read_envelopes` verifica lo schema del DB (anche vuoto) e i tipi
  delle property nelle righe attive; le righe con `Attivo` falso si ignorano senza altri controlli.
  Errori (property mancante o di tipo diverso, `Tipo` sconosciuto, scadenza senza importo previsto,
  quota manuale insieme alla scadenza, nessuna delle due, parole chiave sul bankroll, nomi duplicati,
  piu di un bankroll, importi con piu di 10 decimali) → report `UNKNOWN` e nessuna riga di stato.
  Dal 2026-12-02 nomi ripetuti e piu bankroll sono ammessi come cicli senza sovrapposizioni (vedi
  "Cicli Delle Buste").
  `Periodicita (mesi)` e solo informativa (serve al ribasamento manuale).
- **Quote**: la quota del mese conta per intero dal primo giorno del mese. Con scadenza nello
  stesso mese della data saldo o prima (mesi <= 0) la quota e 0. Dopo il mese di scadenza nessuna
  quota e stato "da ribasare"; saldo negativo → "scoperta" (entrambi possibili).
- **Collegamento**: parole chiave a parola intera sul `Name`, solo righe con `Outcome` o `Income`
  e data **strettamente successiva** alla data saldo; per questo, all'introduzione delle buste, i
  mesi precedenti alla data saldo non hanno cambiato tipo (vedi il limite noto sul ribasamento). Precedenza della tabella: `adjustment` e `poker` vincono, una
  riga di trasferimento o legacy con una parola chiave diventa `sinking`.
- **Riga su piu buste**: attribuita alla prima per nome (senza maiuscole) e `page_id`, contata una
  volta sola; il report la segnala con l'anomalia "collegata a più buste". Scelta deterministica e
  visibile: l'utente la risolve rendendo piu specifiche le parole chiave.
- **Report**: `MonthReport.envelopes` (nome, tipo, quota, quote del mese e totali, pagamenti e
  rimborsi del mese e dalla data saldo, saldo a fine mese, stati, righe collegate) ed
  `envelope_quotas`; compaiono solo le buste con data saldo entro la fine del mese. Risparmio libero
  del mese al netto delle quote del mese; obiettivo annuale al netto delle quote da gennaio. La query
  unica del servizio parte dalla data saldo piu vecchia se e prima di gennaio.
- **Riga di stato**: con buste configurate le legge dopo aver aperto Notion; le righe `sinking` non
  contano nelle regole, come nel report. Un pagamento di una busta non produceva riga di stato; dal
  2026-12-02 mostra il saldo della busta (sezione "Comando /accantonamenti" sotto).
- **Limite noto (review del passo 9)**, **risolto il 2026-12-02**: un ribasamento fatto modificando
  la riga spostava in avanti la data saldo, quindi i pagamenti del ciclo chiuso tornavano spese e le
  sue quote sparivano dai mesi passati e dal progressivo annuale. Ora si ribasa con una riga nuova
  (sezione seguente); modificare la riga esistente resta possibile ma riscrive la storia.

### Cicli Delle Buste (2026-12-02)

Blocco `envelope-cycles`, decisione dell'utente: **ribasare = creare una riga nuova per il nuovo
ciclo; la vecchia resta, chiusa con una data**. Ogni riga attiva del DB `Accantonamenti` e un
**ciclo** di una busta; il motore usa per ogni transazione e per ogni mese il ciclo valido in quel
periodo, cosi i report passati non cambiano.

- **Property** `Chiusa il` (date, opzionale). Vuota = ciclo in corso; valorizzata = ciclo chiuso.
  Se la property non esiste nel DB tutto funziona come prima (ogni riga e un ciclo in corso); se
  esiste deve essere di tipo `date` (altrimenti "Dati in Notion non validi", anche col DB vuoto).
  Una data con orario si converte nel giorno locale, come le altre date.
- **Righe** di un ciclo: data > `Data saldo iniziale` e, se chiuso, <= `Chiusa il`. Il giorno di
  chiusura appartiene al ciclo vecchio; il nuovo ciclo parte di norma con `Data saldo iniziale` =
  `Chiusa il` del vecchio e prende le righe dal giorno dopo. Dopo la chiusura senza un ciclo nuovo
  le righe con le parole chiave tornano spese normali.
- **Quote**: un ciclo matura la quota nei mesi dopo il mese della data saldo fino al mese di
  scadenza (come prima) **e fino al mese di chiusura incluso**. Il ciclo nuovo che parte nel mese
  di chiusura matura dal mese dopo. Quindi il mese di chiusura ha la quota del ciclo vecchio (una
  volta sola) e i pagamenti del mese si dividono per data, mai contati due volte ne persi. Esempio
  inventato: ciclo vecchio dal 31/05 chiuso il 15/09, nuovo dal 15/09: quote giugno-settembre dal
  vecchio, da ottobre dal nuovo; un pagamento del 15/09 va al vecchio, uno del 16/09 al nuovo. La
  quota di un ciclo non cambia quando lo si chiude.
- **Chiusa a meta mese**: nel report di quel mese compaiono **entrambi** i cicli, prima il vecchio
  (icona 🔒, "chiusa il GG/MM/AAAA", stato "ciclo chiuso", saldo alla chiusura) poi il nuovo (a
  parita di data saldo il ciclo chiuso viene prima). Un
  ciclo chiuso non e mai "da ribasare"; puo essere "scoperta" se e stato chiuso in negativo. Nei
  mesi precedenti alla chiusura il ciclo compare come allora (in corso, anche "da ribasare");
  dopo il mese di chiusura non compare piu.
- **Cicli validi**: piu righe con lo stesso `Name` (senza maiuscole) sono ammesse se i periodi non
  si sovrappongono: in ordine di data saldo, ogni ciclo tranne l'ultimo deve essere chiuso e la sua
  `Chiusa il` non dopo la data saldo del successivo (un buco fra i cicli e ammesso: nel buco nessuna
  quota e nessun collegamento). Due cicli in corso con lo stesso nome, cicli sovrapposti, lo stesso
  nome con `Tipo` diversi o `Chiusa il` prima della data saldo → "Dati in Notion non validi" con il
  nome della busta. Il bankroll segue la stessa regola su **tutti** i cicli `bankroll`, anche con
  nomi diversi: al massimo uno in corso, periodi senza sovrapposizioni.
- **`Attivo`** falso esclude la riga del tutto (righe create per errore). Per chiudere una busta che
  non serve piu si usa `Chiusa il`, non `Attivo`: cosi la storia resta.
- **Letture invariate**: le buste si leggono una volta; la query parte dalla data saldo piu vecchia
  dei soli cicli mostrati nel mese (cicli con data saldo entro la fine del mese e non chiusi prima
  del suo inizio), quindi un ciclo chiuso anni prima non allarga la lettura. Le sue quote e i suoi
  collegamenti valgono comunque per le righe gia lette (anno della regola annuale). Il controllo
  `incomplete_data` guarda le righe dalla data saldo piu vecchia dei cicli mostrati.
- **JSON** di `month_check`: nessuna chiave nuova; un ciclo chiuso nel mese ha il flag `closed` (la
  data di chiusura compare nel testo). Senza cicli chiusi il JSON e identico a prima.
- **Testo**: quando una busta e "da ribasare", sotto l'elenco delle buste compare una riga che
  spiega la procedura (data in `Chiusa il` sulla riga attuale, nuova riga con stesso nome, `Data
  saldo iniziale` e `Saldo iniziale` del ribasamento). `/budget` e la riga di stato usano lo stesso
  motore (risparmio libero al netto delle quote; collegamento per data).

### Comando /accantonamenti E Saldo Nella Riga Di Stato (2026-12-02)

Blocco `envelope-command`.

- **`/accantonamenti`**: per ogni ciclo **in corso a oggi** (data saldo entro oggi e `Chiusa il`
  vuota o successiva a oggi; il giorno di chiusura il ciclo vecchio non compare piu) una riga con
  icona (✅, ⚠️ da ribasare, ❌ scoperta), nome e saldo, piu per gli accantonamenti una riga con la
  quota del ciclo ("quota ferma dopo la scadenza" se da ribasare) e scadenza con importo previsto
  (o "senza scadenza"). Ordine: accantonamenti per nome, poi il bankroll. Se una busta e da
  ribasare segue la riga della procedura (`REBASE_HINT`). Cicli chiusi mai mostrati.
- **Saldo a oggi** = `envelope_report` del motore (lo stesso calcolo della sezione "Buste:" del
  report) con fine periodo = oggi: saldo iniziale + quote fino al mese corrente **incluso** (la
  quota del mese conta dal primo giorno, come nel report del mese corrente) + movimenti collegati
  con data fino a oggi. Rispetto alla sezione "Buste:" del report del mese corrente cambiano: le
  righe datate dopo oggi (non contano), i cicli mostrati (solo quelli in corso oggi, non quelli
  chiusi nel mese) e i controlli di integrita (sotto: per esempio un pagamento di busta senza
  importo sospende i saldi di `/accantonamenti`, mentre nel report del mese resta un'anomalia con
  `OK`). Il testo lo dice ("Saldi con la quota di <mese> e i movimenti fino a oggi.").
- **Letture**: buste, poi una sola query dalla data saldo piu vecchia dei cicli in corso a domani;
  niente budget ne righe senza data. Gateway nuovo a ogni comando (vede subito le modifiche),
  `block=False`, lavoro in `asyncio.to_thread`. Errori con i motivi di "Integrita Del Report":
  Notion non raggiungibile, dati non validi (nome della busta), dati incompleti (righe con relation
  non risolte dopo la data saldo piu vecchia, e righe non valide che possono toccare una busta in
  corso: parola chiave o `Poker` dopo la data saldo del ciclo; elencate col motivo), errore di
  calcolo. Senza `[envelopes]` nel
  TOML: messaggio che le buste non sono configurate.
- **Riga di stato dopo un pagamento**: una spesa salvata che il motore classifica `sinking` produce
  `✉️ <busta>: saldo X€ dopo questo pagamento` (piu "❌ Busta scoperta: il saldo è sotto zero." se
  negativo) invece delle regole. Busta = prima per nome fra quelle collegate (come nel report);
  ciclo non in corso oggi (chiuso, anche oggi) → nessuna riga; la versione Notion della pagina
  (dalla query o, se la query non la mostra, letta per id) deve essere ancora una spesa normale
  pagata dalla stessa busta (data nel ciclo, nome, niente poker, rettifica, entrata, trasferimento o
  legacy), altrimenti nessuna riga; pagina cestinata → nessuna riga. Le spese recenti assenti dalla
  query si leggono per id (cestinate o spostate fuori dal ciclo non contano). Saldo a `max(oggi, data della spesa)` con lo
  stesso calcolo: per una spesa retrodatata include anche i movimenti fra la spesa e oggi, quindi e
  il saldo a oggi, non quello subito dopo la spesa; una query dalla data saldo del ciclo, niente budget; cache, spese recenti,
  versione Notion della riga salvata, silenzio dopo `/annulla` e con righe non risolte o non valide
  nella finestra del ciclo come per la riga delle regole. Entrate (rimborsi) e poker non hanno
  riga di stato.

### Rinviato

- Relation `Accantonamento` compilata dall'LLM: rischio di collegamenti sbagliati, tocca
  `app/llm.py`. Prima parole chiave. (Unico rinvio rimasto del punto aperto 8.)

### Dati Osservati

Le osservazioni sui dati reali (come sono registrati poker, apparamenti, interessi, righe legacy,
anomalie) sono nel file locale non committato [`docs/private/user-finance-context.md`](private/user-finance-context.md).

## Integrita Del Report (2026-12-02)

Regola concordata con l'utente: il report non dice mai `OK` con dati mancanti in silenzio; dice
chiaramente che i dati sono incompleti e, per una busta, quale busta e quale campo. **`OK` non vuol
dire "tutte le righe del mese nei totali"**: le righe del mese non valide (importo mancante o non
valido, XOR, senza categoria) restano fuori dai totali con report `OK` e compaiono come anomalie
(`/budget` mostra regole e valori insieme al numero di anomalie); le righe senza data non entrano mai
nei totali e hanno un conteggio separato. Diventano `UNKNOWN` le righe che possono cambiare il
risultato senza essere visibili nel mese (sotto). Meccanismo
scelto (il piu semplice coerente con gli stati esistenti): **un solo stato `UNKNOWN`** del report
piu il motivo in `MonthReport.problem` (`ReportProblem`: `kind`, `detail`, `rows`; nel JSON di
`month_check` la chiave `problem`, `null` con dati completi). Con `UNKNOWN` nessun totale e ogni
regola `UNKNOWN`, come prima.

| Motivo (`kind`) | Quando | Testo per l'utente |
|---|---|---|
| `unreachable` | lettura Notion fallita, paginazione incompleta | "Notion non è raggiungibile" (invariato) |
| `invalid_data` | `InvalidDataError` (`app/analysis/errors.py`): busta malformata, colonna `Budget` mancante o non numerica in `Outcome`, budget non valido o ambiguo, schema delle transazioni, data o fuso malformati | "Dati in Notion non validi: <dettaglio>"; il dettaglio nomina busta o categoria e property quando le conosce, altrimenti e generico (schema, date); mai importi |
| `incomplete_data` | una riga usata dai conti ha relation non risolte o troncate (dal 2026-12-02), oppure e non valida fuori dal mese o senza nome con una regola a tag (sezione "Casi Rari Del Report") | con sole relation non risolte "Dati incompleti: N movimenti con categoria o conto non riconosciuti in Notion"; negli altri casi "N movimenti da correggere in Notion". `/report` e il CLI testuale elencano data e nome (e il motivo, se non sono solo relation); `/budget` rimanda a `/report`; il JSON ha i riferimenti alle righe senza i codici del problema |
| `engine_error` | qualunque altra eccezione del motore (es. `page_id` duplicato) | "Errore nel calcolo del report"; nei log solo il tipo |

- **Righe che contano per `incomplete_data`**: quelle del mese; quelle da gennaio se c'e una regola
  annuale attiva; quelle successive alla data saldo piu vecchia se ci sono buste. Non contano il
  giorno di margine ai bordi (serve solo ad abbinare i trasferimenti) e le righe senza data. Non si
  prova a capire quali regole la riga toccherebbe: una categoria sconosciuta puo essere qualunque
  categoria, un conto sconosciuto puo essere legacy, quindi tutte le regole diventano `UNKNOWN`.
- **Schema**: `read_category_budgets` legge lo schema del DB `Outcome` prima delle righe (una
  chiamata in piu): servono `Name` title e `Budget` number. `query_transactions` verifica lo schema
  del DB delle transazioni (`Name`, `Amount`, `Date`, relation `Account`/`Outcome`/`Income`): una
  colonna rinominata farebbe leggere le relation come vuote. Entrambi → `invalid_data`.
- **Regola annuale disattivata** con righe da gennaio incomplete: il mese non si blocca, la regola
  resta `DISABLED` senza valore.
- **Riga di stato** (passo 8): resta "in caso di errore nessun messaggio"; dati non validi, una
  riga del mese con relation non risolte o una riga del mese non valida (`unclassified`: importo
  mancante o non valido, XOR, nessuna categoria) → nessuna riga di stato, log col solo tipo.
- **`/budget`** mostra anche "N righe senza data: dettagli con /report" (il conteggio, come nel
  report, riguarda tutte le righe senza data, non solo quelle del mese). Compare quando il conteggio
  e disponibile e maggiore di zero, anche con `UNKNOWN`; manca se il motore fallisce
  (`engine_error`).
- **Limiti noti della review del 2026-12-02**: chiusi dal blocco `report-edge-cases` (sezione
  "Casi Rari Del Report"). Resta voluto: righe non valide (importo mancante, XOR, senza categoria)
  **del mese** sono anomalie visibili con report `OK`.
- **Testi**: `/report` e `month_check` usano lo stesso testo (`report_text.problem_text`);
  `/budget` la stessa frase con "❔" e, per dati incompleti, "Dettagli con /report". Il bot
  risponde solo all'utente in allowlist in chat privata, quindi il nome della busta si puo
  mostrare; i messaggi di `InvalidDataError` non contengono mai importi.

## Casi Rari Del Report (2026-12-02)

Blocco `report-edge-cases` (punto aperto 6 del checkpoint, salvo il ribasamento chiuso prima).

- **Abbinamento dei trasferimenti**: non piu greedy. Per ogni gruppo di gambe collegate (stesso
  importo, data ±1 giorno, almeno una categoria di trasferimento comune) si cerca l'abbinamento uno a
  uno che, nell'ordine: abbina piu righe **del mese** possibile (le righe del giorno di margine fanno
  solo da contropartita e non "rubano" la coppia a una riga del mese), poi piu righe in tutto, poi
  la data piu vicina, poi l'ordine stabile (data, `page_id`). Ricerca esatta fino a 10 uscite e 10
  entrate collegate; oltre (gruppi enormi non realistici) il migliore, con le stesse priorita, fra
  l'abbinamento in ordine usato prima e un greedy per distanza: mai peggio di prima. Il risultato non dipende
  dall'ordine di lettura e non cambia nei casi senza ambiguita. Limite inevitabile: con coppie
  uguali ai bordi la scelta favorisce l'assenza di anomalie nel mese; una gamba davvero mancante a
  cavallo puo restare nascosta se un'altra riga uguale del giorno di margine la copre.
- **Giorno di margine con relation non risolta**: una gamba senza coppia non e "senza
  contropartita" se c'e una riga "jolly" che puo esserne la contropartita: categoria non
  riconosciuta solo sul lato opposto (per un'uscita solo `Income` non risolto, nessuna categoria
  `Outcome`), stesso importo, data ±1 giorno, di tipo `expense`, `income` o `unclassified` (mai un
  trasferimento ne un tipo che lo precede: poker, rettifica, busta, legacy restano tali qualunque
  sia la categoria mancante). Ogni jolly copre una sola gamba; le gambe del mese scelgono per prime
  (review Codex del blocco). Nel mese quella riga rende comunque il
  report `UNKNOWN`; nel giorno di margine non genera piu anomalie sul mese.
- **Righe non valide fuori dal mese** (importo mancante o non valido, XOR, nessuna categoria): se
  rientrano nel periodo usato da una regola annuale attiva (da gennaio) o da un ciclo di busta
  mostrato (dopo la data saldo piu vecchia), il report e `UNKNOWN` con `incomplete_data`, come le
  relation non risolte; `/report` le elenca con il motivo ("Dati incompleti: N movimenti da
  correggere in Notion"). Con una regola annuale solo disattivata il mese non si blocca e la regola
  resta `DISABLED` senza valore. Quelle del mese restano anomalie con report `OK` (sono gia
  visibili nel mese). `/accantonamenti` tratta allo stesso modo le righe non valide nella sua
  finestra che possono toccare una busta in corso (regola della review `envelope-command`).
- **`Name` vuoto**: nuova anomalia `missing_name` ("nome mancante", nome mostrato come "(senza
  nome)"). Soluzione piu semplice coerente: una **spesa effettiva** senza nome rende il report
  `UNKNOWN` (`incomplete_data`) solo se puo toccare una regola a tag **attiva** nel suo periodo: un
  limite con filtro sui tag (e la categoria del filtro, se c'e) oppure un budget di categoria Notion
  con un'esclusione a tag su quella categoria. Altrimenti e solo un'anomalia. La riga di stato tace
  se una spesa del mese senza nome puo toccare una regola a tag toccata dalla spesa salvata, nella
  versione di Notion se la mostra gia (scelta una volta dopo la lettura, per il controllo e per il
  risultato).
  **Limite noto (buste)**: le parole chiave si cercano nel `Name`, quindi una spesa senza nome non
  si collega mai a una busta. Con importo, data e categoria validi resta una spesa effettiva: il
  report mensile la conta come spesa ordinaria (con l'anomalia "nome mancante") e `/accantonamenti`
  mostra il saldo con ✅ senza quel pagamento. Da decidere se un nome mancante debba sospendere il
  saldo delle buste.
- **Motivi nel testo**: le righe da correggere mostrano il motivo quando non sono solo relation non
  risolte (stessa frase di prima in quel caso). Il JSON di `month_check` non cambia forma: le righe
  di `problem` restano senza codici.
- **Righe senza data**: il conteggio compare anche con report `UNKNOWN` in `/report`,
  `month_check` e `/budget`, quando e disponibile (non dopo un errore di lettura o del motore).
- **Confini UTC**: vedi "Righe Senza Data" (query dal giorno prima, confini locali esatti nel
  gateway). La data locale si calcola dall'intero oggetto `Date` di Notion: un orario senza offset
  usa il suo `time_zone`, per il filtro, le righe (anche lette per id) e le date delle buste.
  `None` solo per una data assente: una data malformata (non ISO, `start` non testuale, oggetto
  senza `start`) o un fuso vuoto, non testuale o sconosciuto quando serve sono "dati non validi",
  mai una riga senza data.
- **Relation troncata** (finding della review `envelope-command`): prima faceva fallire tutta la
  lettura (`unreachable`), anche per una riga del giorno di margine come domani in
  `/accantonamenti` o nella riga di stato. Ora il gateway scarta prima le righe fuori dal periodo
  per data locale e marca come non risolta (segnaposto `(relation troncata)` in
  `unresolved_relations`) una riga con relation troncata: nella finestra effettiva diventa "dati
  incompleti" con la riga elencata, nel margine e ignorata come le altre relation non risolte.
  `review_labels` non propone mai modifiche per righe con relation non risolte e, prima di
  scrivere, rifiuta una pagina con relation `Outcome` o `Income` troncata (`StalePageError`).

## Velocita Della Riga Di Stato (2026-12-02)

Blocco `status-speed` (misure nello storico del checkpoint: `git show e6e24a1:docs/CHECKPOINT.md`). Decisioni:

- **Cache solo per la riga di stato**: gateway (schema e titoli delle relation), budget e buste per
  al massimo 10 minuti (`STATUS_CACHE_TTL_SECONDS`), mai le transazioni del mese. In cambio la riga
  di stato puo usare per al massimo 10 minuti budget, colonne o titoli vecchi dopo una modifica in
  Notion; una categoria **nuova** si vede subito (un id sconosciuto fa rileggere i titoli). Se la
  rilettura scopre una categoria o un conto rinominati, la lettura e "dati non validi, riprova"
  (mai conti con titoli misti).
- **`/budget` e `/report` senza cache**: gateway nuovo a ogni comando, chiuso alla fine, cosi
  vedono subito ogni modifica. Tutte le letture dei DB relazionati chiedono a Notion solo le
  property necessarie (`filter_properties`), con rilettura completa se Notion ne omette una.
- **Spese ravvicinate**: il bot ricorda per 5 minuti le righe salvate per chat e la riga di stato le
  aggiunge a quelle lette da Notion se mancano (vale la versione di Notion). `/annulla` le toglie;
  nessuna riga di stato parte se una spesa contata e stata annullata, se un `/annulla` e in corso o
  e stato tentato (anche fallito) dopo la programmazione, ne se e stata programmata da piu di 3
  minuti. Memoria per chat, al massimo 50 righe per 5 minuti.
- **Differenza fra le due righe di stato** (limite noto, review della documentazione del
  2026-12-02): la riga delle **buste** rilegge per id (`read_transaction`) la spesa salvata e le
  spese recenti assenti dalla query; la riga delle **regole** no. Se la spesa appena salvata (o una
  recente) manca dalla query del mese perche cestinata, privata della data o spostata oltre il
  giorno di margine nei secondi del calcolo, la riga delle regole usa la copia locale. Se invece
  Notion la mostra con una data fuori dal mese o senza data, nessuno stato.

## Domande Aperte

1. **Categorie Notion nuove**: chiusa per ora (`Poker` e `Apparamento` create; il resto con i tag).
2. **Conti di risparmio**: superata dal modello delle buste (2026-11-30).
3. **Poker e rettifiche**: risolte con le categorie `Poker` e `Apparamento` (2026-11-30).
4. **Rimborsi**: riducono la spesa della categoria originale, o restano entrate (comportamento
   attuale dopo il commit `2913469`)?
5. **Hosting**: riaprire ora la scelta Lambda o rimandarla a quando servono notifiche programmate
   e Mini App? Vedi [`hosting-feasibility.md`](hosting-feasibility.md): niente filesystem
   persistente, e il limite di 250 MB va risolto comunque.
6. **Stato persistente per Phase 2–3**: deduplica delle notifiche e raccomandazioni accettate
   richiedono storage. Dove: DynamoDB (se Lambda), una pagina/DB Notion dedicato, o SQLite (se VM)?
7. **Abbonamenti**: verificare lo schema reale del DB `Subscriptions` (Pricing, Billing frequency,
   Renewal date, Type, Account) prima di leggerlo.

## Piano Incrementale

**Phase 1: motore e Telegram** (ordine aggiornato il 2026-11-30; dettagli operativi dei passi
in corso in [`CHECKPOINT.md`](CHECKPOINT.md))

1. ✅ `NotionGateway.query_transactions(start, end)`: lettura paginata, testata con client finto.
2. Etichettatura al salvataggio: prompt LLM e parser regolistico per `Poker` e `Apparamento`.
3. Script di revisione delle righe storiche (anteprima, poi scrittura delle sole proposte
   approvate) + `NotionGateway.update_categories`.
4. `app/analysis/`: `StoredTx` in `records.py`, `ledger.py` con la tabella di precedenza, test di
   partizione con fixture sintetica.
5. `analysis/rules.py`: tre tipi di regola, stati, `Budget` da Notion, TOML (example committato,
   reale ignorato).
6. `scripts/month_check.py --month YYYY-MM` + target `make`: stampa lo stato delle regole del mese,
   da confrontare a mano con l'analisi reale dell'utente. Legge Notion reale, non scrive.
7. Comandi Telegram `/budget` e `/report [YYYY-MM]`. Decisioni del passo: sola lettura, solo chat
   privata degli id in `TELEGRAM_ALLOWED_USER_IDS` (dal 2026-12-02 l'allowlist vale per tutto il
   bot: blocco `allowlist-all` nel checkpoint), gateway Notion nuovo a ogni report, TOML
   opzionale letto a ogni comando, testo semplice diviso entro 4096 unita UTF-16.
8. Riga di stato delle regole toccate dopo ogni salvataggio. Decisioni del passo: messaggio
   separato dopo la conferma (task in background, lavoro Notion fuori dal loop), solo spese
   `expense` e regole mensili di limite che contano la riga, valori sul mese della data della
   spesa con una sola query del mese, riga appena salvata aggiunta se Notion non la restituisce
   ancora, stesse restrizioni di accesso di `/budget` (anche niente chat Business), nessuna riga
   per una spesa annullata con `/annulla` durante il calcolo Dal blocco `status-speed`: cache di 10 minuti
   e spese recenti della chat (sezione "Velocita Della Riga Di Stato").
9. Buste virtuali (DB `Accantonamenti`, tipo `sinking`, risparmio libero al netto delle quote).
   Decisioni del passo in "Decisioni Del Passo 9" (sezione Accantonamenti).

**Phase 2: monitoraggio proattivo** (dopo la decisione sull'hosting)

10. Lettura del DB `Subscriptions` e avvisi di rinnovo.
11. Notifiche programmate con deduplica sui cambi di stato.

**Phase 3: consulente AI**

12. Report discorsivo dell'LLM a partire da `MonthReport` (solo aggregati).
13. Raccomandazioni persistenti: proposta → accettata → regola attiva → misura dell'effetto.

**Phase 4: Telegram Mini App**

14. Endpoint JSON autenticato con `initData` + pagina con grafici (budget, categorie, storico).

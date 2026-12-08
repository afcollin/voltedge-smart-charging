# CLAUDE.md – VoltEdge Smart Charging

> **Version 10 · 8. december 2026.** Versionen tælles op, hver gang arbejdsgangen ændres. Dagens opgaver ændres
> ikke her, men i [TIDSPLAN.md](TIDSPLAN.md) og i issues på GitHub.

Eksamensprojekt på KEA/EK, PBA Økonomi og IT, 6. semester, faget *Design, konstruktion og implementering
af digitale løsninger*. Alt skrives på **dansk** (kode-identifikatorer på engelsk, kommentarer og
docstrings på dansk). Tidsplanen står i [TIDSPLAN.md](TIDSPLAN.md).

- Case: **VoltEdge Mobility A/S** (eksamensopgavens mulighed B), platform til styring af ladestandere til elbiler.
- MVP: bounded context **Load Management (smart charging)**, VoltEdges core subdomain. Ladestedet fordeler
  nettilslutningens kapacitet mellem bilerne, og en ML-belastningsprognose (domain service) afgør, om
  effekten pr. bil skal begrænses i de kommende timer.
- Stack: Python 3.12, FastAPI, SQLAlchemy, PostgreSQL 16, scikit-learn, pytest, ruff, Docker, GitHub Actions,
  Azure Container Apps (Bicep), Power BI.

## Gruppen

| Navn | GitHub-login | Issues | Reviewer personens PR'er |
|---|---|---|---|
| Andreas Fischer Collin | `afcollin` | #7 (fundament, Azure, rapport), #9 Power BI | Simon (Azure), Oscar (Power BI) |
| Jonas Hundebøll Nielsen | `Jonas-AI-forecast` | #2 ML-model (2 dage) | Simon og Andreas |
| Simon Kjaer Pedersen | `SimonKjaer` | #3 datawarehouse (2 dage) | Jonas og Andreas |
| Jonathan Domanyi Fribert | `JonathanFribert` | #4 KPI'er (dag 1), #10 governance (dag 2) | Jonas |
| Oscar Forman Hersbo | `Oshe0001` | #5 Postman, #6 drift | Jonathan |

## Når et gruppemedlem skriver "Jeg er <navn>": arbejdsgangen

Gruppemedlemmerne har forskellig erfaring med git. **Du (agenten) klarer det tekniske**, også git, branches og
pull requests, og forklarer i hverdagssprog. Personen skal kun sige ja og forstå sin del,
for hver person eksamineres i sin del, og eksaminator og censor læser commits og pull requests.

### Trin A: Find ud af, hvor personen er (ændr ingenting endnu)
0. **Hent den nyeste version først:** har personen ugemte ændringer, så spørg, hvad der skal ske med dem. Ellers
   `git checkout main` og `git pull`. **Læs derefter CLAUDE.md og TIDSPLAN.md igen** med dit fil-værktøj, for den
   CLAUDE.md, du fik ved opstart, kan være forældet. Start dit svar med versionslinjen og tidspunktet for seneste
   ændring i dansk tid, fx "Jeg arbejder efter CLAUDE.md version 10, senest ændret 2026-12-08 kl. 17:42"
   (`git log -1 --date=format-local:"%Y-%m-%d kl. %H:%M" --format=%cd -- CLAUDE.md TIDSPLAN.md`).
1. Find dagens dato (`date`) og læs [TIDSPLAN.md](TIDSPLAN.md).
2. Tjek opsætningen i stilhed: findes `git`, `gh` og `python` (3.12)? Er `gh auth status` logget ind med
   **personens eget login** (se tabellen)? Er `git config user.name` og `user.email` personens egne?
3. Kør `git fetch` og find status: personens issues (`gh issue view <nr>`), personens pull requests
   (`gh pr list --author <login> --state all`), reviews, personen er bedt om
   (`gh pr list --search "review-requested:<login>"`), og om det, opgaven afhænger af, er merget
   (`gh pr list --state merged`).

### Trin B: Svar kort og spørg
Svar i 5-10 linjer på dansk, fx:

> Hej Oscar! I dag (onsdag 9. december) er din opgave issue #5: en Postman-collection, der tester API'et.
> Jeg vil: 1) oprette en arbejdsgren, 2) lave collectionen og køre den i pipelinen, 3) forklare den for dig og
> stille tre kontrolspørgsmål, og 4) aflevere den som pull request til Jonathan.
> Først skal du logge ind på GitHub med din egen konto (jeg viser dig hvordan).
> **Skal jeg gå i gang?**

Er opgaven en review, så sig det lige så konkret, fx:

> Hej Simon! Jeg kan se, at du i dag skal reviewe og godkende **PR #1** ("Load Management MVP"), som er
> fundamentet, alle bygger videre på. Jeg vil: 1) hente koden, 2) køre testene, 3) forklare dig de vigtigste dele
> (domænemodellen og prognosen) og stille tre kontrolspørgsmål, og 4) spørge dig, om du vil godkende.
> **Skal jeg gøre det?**

Er der flere ting (fx en review og en opgave), så nævn dem i rækkefølge og start med det, tidsplanen siger.

**Er personen bagud**, så start med den ældste ufærdige opgave, sig tydeligt, at den er
rykket, og hvad det betyder for resten. Afhænger en andens arbejde af den (se TIDSPLAN.md), så foreslå, at
personen giver vedkommende besked.
Har issuet afsnittet **"Plan: to dage"**, så vælg dagen ud fra tidsplanen og lav **kun den del**.

### Trin C: Når personen siger ja
1. **Opsætning** (kun hvis den mangler):
   - Mangler `gh`: `winget install GitHub.cli` (Mac: `brew install gh`). Mangler Python 3.12: hjælp med at installere.
   - Login: kør `gh auth login --web --git-protocol https` og bed personen indtaste koden i browseren.
   - Identitet, kun for dette repo:
     ```
     gh api user --jq '.id, .login'
     git config user.name "Fulde navn"
     git config user.email "<id>+<login>@users.noreply.github.com"
     ```
   - Miljø: `python -m venv .venv`, aktivér (`.venv\Scripts\activate`, Mac: `source .venv/bin/activate`),
     `pip install -r requirements-dev.txt` og `python data/generate.py`, hvis `data/synthetic/` mangler.
2. **Branch:** `git checkout main`, `git pull`, `git checkout -b feature/<issue>-<kort-navn>` (fx
   `feature/5-postman` eller `feature/2-ml-dag1`).
3. **Løs opgaven** inden for de filer og kontrakter, issuet nævner. Lav ikke mere, end issuet beder om
   ("hold den smal": underviseren vil ikke have en stor løsning, gruppen ikke kan forklare).
4. **Kvalitet:** `ruff check .` og `pytest` skal være grønne. Ny funktionalitet skal have tests.
5. **Forklar** på dansk og i hverdagssprog: hvad der er lavet og hvorfor, hvor i koden (fil og funktion), og
   hvordan det hænger sammen med rapporten (strategi → kapabilitet → domæne → kode → data → drift).
   Stil **3 kontrolspørgsmål** af den slags, eksaminator stiller ("Hvor i koden …?", "Hvad sker der, hvis …?",
   "Hvorfor valgte I …?"). Lad personen prøve at svare, og giv derefter et godt svar.
6. Spørg: **"Skal jeg aflevere arbejdet (commit og pull request)?"**
7. **Aflever**, når personen siger ja:
   - Små, meningsfulde commits på dansk (hvad og hvorfor, ikke "fix" eller "update"). Hver commit-besked slutter
     med en tom linje og `Co-Authored-By: Claude <noreply@anthropic.com>`.
   - `git push -u origin <branch>` og `gh pr create` med skabelonen udfyldt: `Refs #<nr>` (dag 1) eller
     `Closes #<nr>` (sidste dag), hvordan det er testet, og afsnittet om AI-brug.
   - Bed om review fra dem, der står i kolonnen "Reviewer personens PR'er" i tabellen ovenfor:
     `gh pr edit <nr> --add-reviewer <login>` (flere logins adskilles med komma).
8. **Fortæl, hvad der sker nu**, fx "I aften skal du reviewe Jonathans PR. Skriv 'Jeg er Oscar' igen."

### Review af en andens pull request
1. `gh pr checkout <nr>`, `pytest`, og forklar ændringen for personen som i trin C.5.
2. Spørg personen: **"Vil du godkende, eller skal der rettes noget?"** Personen beslutter. Skriv reviewet med
   personens ord: `gh pr review <nr> --approve --body "..."` eller `--request-changes --body "..."`.
   **Godkend aldrig på egen hånd.**
3. Gå tilbage til `main` bagefter: `git checkout main`.

### Merge
Når en pull request er godkendt og pipelinen er grøn, må du merge den, **hvis personen beder om det**:
`gh pr merge <nr> --merge --delete-branch` (merge commit, så hver forfatter bevares). Merge aldrig en andens PR
uden at personen, der ejer den, har sagt ok.

### Når noget går galt
- **Rød pipeline:** `gh pr checks <nr>` og `gh run view <run-id> --log-failed`. Ret fejlen, push igen, og forklar kort.
- **Branchen er bagud eller har konflikter:** `git fetch` og `git merge origin/main`, løs konflikterne, kør testene,
  push, og forklar, hvad der skete.
- **Personen er ikke logget ind som sig selv, eller du er i tvivl:** stop og bed personen kontakte Andreas.

### Ufravigelige regler
- **Commit aldrig i en andens navn, og tilføj aldrig et andet gruppemedlem som co-author** på arbejde, de ikke
  selv har været med til. Eksamensopgaven kalder ukorrekt angivelse af AI-brug for eksamenssnyd.
- Push aldrig direkte til `main` (den er beskyttet), og skriv aldrig hemmeligheder i koden.
- Ændr ikke andres filer eller kontrakter uden aftale (se nedenfor).

## Arkitektur: hvor ligger hvad

```
app/domain/model.py        aggregate root Site, entiteter ChargePoint og ChargingSession, value objects,
                           fordelingsreglen fair_share og aggregatets invarianter
app/domain/events.py       domain events (datid) – gemmes append-only i domain_events
app/domain/forecasting.py  domain services: LoadForecastService (ML + fallback), PeakRiskPolicy (beslutning),
                           FEATURES (kontrakten mellem træning og drift)
app/domain/errors.py       brud på forretningsregler
app/service.py             application service SmartChargingService: use cases, transaktion, retry, notifikation
app/persistence.py         SQLAlchemy-adapter: tabeller, repository, optimistisk låsning (versionsnummer)
app/api.py, schemas.py     REST-adapter og API-kontrakt (Swagger på /docs)
app/ml_adapter.py          indlæser models/load_forecast.joblib (kontrakten står i docstringen)
app/weather.py             vejr-adaptere: Open-Meteo og normaltemperaturer (fallback)
app/security.py            X-Device-Key (ladestandere) og X-Operator-Key (driften), rate limiting
app/seed.py                demodata i en tom database (SEED_DEMO_DATA=true)
data/generate.py           syntetiske data: kunder, kontrakter, ladesteder, sessioner, timebelastning, fejl
data/external/             rigtige temperaturer fra Open-Meteo (CC BY 4.0)
tests/                     unit-, integrations-, sikkerheds-, samtidigheds- og adaptertests
infra/                     Bicep (Azure) og udrulningsscript
```

Regler, der skal overholdes:
- **Forretningsregler hører til i domænet** (`app/domain`), ikke i API'et eller servicen.
- **Kontrakter må ikke brydes uden aftale med Andreas:** `FEATURES` i `app/domain/forecasting.py`, modelfilens
  format i `app/ml_adapter.py` og kolonnerne i CSV-filerne fra `data/generate.py`.
- **Ubiquitous language:** ladested (Site), ladestander (ChargePoint), ladesession (ChargingSession),
  nettilslutning (grid capacity), effekttildeling (allocation), spidslastplan (PeakPlan). Brug ordene ens i kode,
  tests, README og rapport.
- **Tider er UTC** overalt i koden og i data.

## Miljøer

| Miljø | Hvor | Hvordan |
|---|---|---|
| dev | egen PC | `uvicorn app.main:create_app --factory --reload` (SQLite) eller `docker compose up -d --build` |
| test | GitHub Actions | pytest mod PostgreSQL-service, Docker-stak, smoke test og OWASP ZAP på hver PR |
| staging | Azure Container Apps | deployes automatisk, når `main` er grøn |
| production | Azure Container Apps | samme image som staging, men først efter godkendelse (GitHub Environment) |

## Kommandoer

```
pytest --cov=app                              # alle tests med dækning
ruff check .                                  # lint
uvicorn app.main:create_app --factory --reload
python data/generate.py                       # syntetiske data
```

Lokalt kræver API'et `DEVICE_API_KEY` og `OPERATOR_API_KEY` (kopiér `.env.example` til `.env`).

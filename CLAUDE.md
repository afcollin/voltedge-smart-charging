# CLAUDE.md – VoltEdge Smart Charging

Eksamensprojekt på KEA/EK, PBA Økonomi og IT, 6. semester, faget *Design, konstruktion og implementering
af digitale løsninger*. Alt skrives på **dansk** (kode-identifikatorer på engelsk, kommentarer og
docstrings på dansk). Rapporten afleveres som Word-fil **fredag 18. december 2026**.

- Case: **VoltEdge Mobility A/S** (eksamensopgavens mulighed B), platform til styring af ladestandere til elbiler.
- MVP: bounded context **Load Management (smart charging)**, VoltEdges core subdomain. Ladestedet fordeler
  nettilslutningens kapacitet mellem bilerne, og en ML-belastningsprognose (domain service) afgør, om
  effekten pr. bil skal begrænses i de kommende timer.
- Stack: Python 3.12, FastAPI, SQLAlchemy, PostgreSQL 16, scikit-learn, pytest, ruff, Docker, GitHub Actions,
  Azure Container Apps (Bicep), Power BI.

## Gruppen

| Navn | GitHub | Ansvar (sværhedsgrad) |
|---|---|---|
| Andreas Fischer Collin | `afcollin` | Fundament: domænemodel, API, CI/CD, Azure (svær) |
| Jonas Hundebøll Nielsen | `Jonas-AI-forecast` | ML-belastningsmodel som domain service (svær) |
| Simon Kjaer Pedersen | `SimonKjaer` | Datawarehouse og ETL med eksterne datakilder (svær) |
| Jonathan Domanyi Fribert | `JonathanFribert` | Power BI-dashboard og KPI-definitioner (enkel) |
| Oscar Forman Hersbo | `Oshe0001` | Postman-collection, ladestander-simulator og drift-dokumentation (enkel) |

## Når et gruppemedlem skriver "Jeg er <navn>": følg denne arbejdsgang præcist

Formålet er, at hvert gruppemedlem selv driver sin opgave med agenten, og at historikken viser det ærligt.
Eksaminator og censor læser commits og pull requests, og hvert medlem eksamineres i sin del.

**0. Tjek identiteten, før der ændres noget.**
- Kør `git config user.name`, `git config user.email` og `gh auth status`.
- Navnet og GitHub-kontoen skal være personens **egne** (se tabellen). Er de Andreas' (`afcollin`) eller tomme,
  så stop og hjælp personen med at sætte sine egne (gælder kun dette repo):
  ```
  gh auth login --web --git-protocol https
  gh api user --jq '.id, .login'
  git config user.name "Fulde navn"
  git config user.email "<id>+<login>@users.noreply.github.com"
  ```
- **Commit aldrig i en andens navn, og tilføj aldrig et andet gruppemedlem som co-author** på arbejde, de ikke
  selv har været med til. Eksamensopgaven betragter ukorrekt angivelse som eksamenssnyd.

**1. Hent den nyeste kode:** `git checkout main` og `git pull`.

**2. Find opgaven:** `gh issue list --assignee @me` (eller find issuet med personens navn i titlen) og derefter
`gh issue view <nr>`. Læs formål og acceptkriterier højt for personen. Er noget uklart, så spørg personen og ikke
dig selv.

Har issuet afsnittet **"Plan: to dage"**, så spørg personen, om det er dag 1 eller dag 2, og lav **kun den del**.
Dag 1 afsluttes med en pull request med `Refs #<nr>`, dag 2 med `Closes #<nr>`. Er dag 2 afhængig af en andens
arbejde (fx Power BI af datawarehouset), så tjek først med `gh pr list --state merged`, at det er merget.

**Første opgave for alle: review af PR #1** (fundamentet). Se afsnittet "Review af en andens pull request" nedenfor.

**3. Opret en branch:** `git checkout -b feature/<nr>-<kort-navn>` (fx `feature/12-ml-model`).

**4. Opsæt miljøet** (første gang):
```
python -m venv .venv
.venv\Scripts\activate            # Windows. Mac/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
python data/generate.py           # syntetiske data i data/synthetic (tager ca. 10 sekunder)
```

**5. Løs opgaven** inden for de filer og kontrakter, issuet nævner. Lav ikke mere, end issuet beder om
("hold den smal": underviseren vil ikke have en stor løsning, gruppen ikke kan forklare).

**6. Kvalitet:** `ruff check .` og `pytest` skal begge være grønne. Ny funktionalitet skal have tests.

**7. Forklar ændringen for personen**, på dansk og i hverdagssprog:
- hvad der er lavet, og hvorfor
- hvor i koden det ligger (filnavn og funktion)
- hvordan det hænger sammen med rapporten (strategi → kapabilitet → domæne → kode → data → drift)

Stil derefter 3-4 kontrolspørgsmål af den slags, eksaminator stiller, fx "Hvor i koden håndhæves …?",
"Hvad sker der, hvis …?" eller "Hvorfor valgte I netop …?". Hjælp personen, til de kan svare selv.

**8. Commit** i små, meningsfulde commits (hvad og hvorfor, på dansk, ikke "fix" eller "update").
Afslut hver commit-besked med en tom linje og:
```
Co-Authored-By: Claude <noreply@anthropic.com>
```

**9. Push og pull request:**
```
git push -u origin feature/<nr>-<kort-navn>
gh pr create --fill
```
Udfyld PR-skabelonen: `Closes #<nr>`, hvordan det er testet, og afsnittet om AI-brug. Bed en anden i gruppen
om review.

**10. Merge aldrig selv.** `main` er beskyttet og kræver en godkendt review og grøn pipeline.

### Review af en andens pull request
`gh pr checkout <nr>`, kør `pytest`, og forklar ændringen for personen. **Personen beslutter og skriver selv
reviewet** (`gh pr review <nr> --approve --body "..."` eller `--request-changes`). Agenten godkender aldrig
på egen hånd.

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
- **Kontrakter må ikke brydes uden aftale:** `FEATURES` i `app/domain/forecasting.py`, modelfilens format i
  `app/ml_adapter.py` og kolonnerne i CSV-filerne fra `data/generate.py`.
- **Hemmeligheder** aldrig i koden: `.env` lokalt, GitHub Secrets i CI, Key Vault i Azure.
- **Ubiquitous language:** ladested (Site), ladestander (ChargePoint), ladesession (ChargingSession),
  nettilslutning (grid capacity), effekttildeling (allocation), spidslastplan (PeakPlan). Brug ordene ens i kode,
  tests, README og rapport.
- **Tider er UTC** overalt i koden og i data.

## Miljøer

| Miljø | Hvor | Hvordan |
|---|---|---|
| dev | egen PC | `docker compose up -d --build` eller `uvicorn app.main:create_app --factory --reload` (SQLite) |
| test | GitHub Actions | pytest mod PostgreSQL-service, Docker-stak, smoke test og OWASP ZAP på hver PR |
| staging | Azure Container Apps | deployes automatisk, når `main` er grøn |
| production | Azure Container Apps | samme image som staging, men først efter godkendelse (GitHub Environment) |

## Kommandoer

```
pytest --cov=app                              # alle tests med dækning
ruff check .                                  # lint
uvicorn app.main:create_app --factory --reload
docker compose up -d --build                  # API, PostgreSQL og Adminer (kræver Docker Desktop)
python data/generate.py                       # syntetiske data
```

Lokalt kræver API'et `DEVICE_API_KEY` og `OPERATOR_API_KEY` (kopiér `.env.example` til `.env`).

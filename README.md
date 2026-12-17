# VoltEdge Smart Charging – Load Management MVP

Teknisk MVP for **VoltEdge Mobility A/S** (eksamensprojekt, PBA Økonomi og IT, 6. semester, EK).
Løsningen realiserer bounded context'en **Load Management (smart charging)**, som er VoltEdges core subdomain:
et ladested fordeler nettilslutningens kapacitet mellem de biler, der lader, og en **ML-belastningsprognose**
afgør, om effekten pr. bil skal begrænses i de kommende timer, så ladestedet ikke overskrider sin nettilslutning.

| | |
|---|---|
| Strategisk mål (casen A3) | 3 *Data-driven services* (load forecasting) og 1 *Scale operations* |
| Udfordringer (casen A4) | A4.2 begrænset load forecasting, A4.3 skalering og driftsstabilitet: spidsbelastning morgen/aften og om vinteren og manuel incident-håndtering, A4.1 ladestandere, der ikke overholder grænsen |
| Kritiske kapabiliteter | Load Management, Charging Session Management, Energy Data Management |
| Bounded context | Load Management (core). Charging Session Billing og Customer & Contract er separate contexts |

**Løsningen kører i Azure Container Apps:**

| Miljø | Swagger | Health check |
|---|---|---|
| Staging | [/docs](https://ca-voltedge-staging.salmonsmoke-0fc0b85d.francecentral.azurecontainerapps.io/docs) | [/health](https://ca-voltedge-staging.salmonsmoke-0fc0b85d.francecentral.azurecontainerapps.io/health) |
| Production | [/docs](https://ca-voltedge-prod.salmonsmoke-0fc0b85d.francecentral.azurecontainerapps.io/docs) | [/health](https://ca-voltedge-prod.salmonsmoke-0fc0b85d.francecentral.azurecontainerapps.io/health) |

`/health` viser miljø, database og den ML-model, der kører. Alle andre endpoints kræver en API-nøgle. Lokalt
bruges testnøglerne i `.env.example` (se [Kom i gang](#kom-i-gang)). Analyser, KPI'er, governance og drift er
beskrevet i dokumenterne under [Dokumentation](#dokumentation).

**Videodemo (9 min):** <https://youtu.be/-kw_EdoyBPo>. Gruppen viser løsningen og fortæller om sine egne dele.

## Arkitektur

```mermaid
flowchart LR
    CP["Ladestandere<br/>(via OCPP-gateway)"] -- "X-Device-Key<br/>sessioner, målinger, fejl" --> API
    OPS["Driften / kontrolcenter"] -- "X-Operator-Key<br/>ladesteder, prognoser, events" --> API
    subgraph LM["Load Management (FastAPI, Docker / Azure Container Apps)"]
        API["REST API"] --> SVC["SmartChargingService<br/>(application service)"]
        SVC --> DOM["Domæne<br/>Site-aggregat, fair_share"]
        SVC --> FC["LoadForecastService<br/>(domain service)"]
        FC --> ML["ML-model<br/>models/load_forecast.joblib"]
        FC -. "fejl eller ingen model" .-> FB["Fallback<br/>sæsonbaseret gennemsnit"]
        SVC --> REPO["Repository"]
        REPO --> DB[("PostgreSQL<br/>sites · sessions · domain_events<br/>hourly load · forecasts")]
    end
    SVC -- "temperatur" --> W["Open-Meteo<br/>(fallback: normaltemperatur)"]
    SVC -- "GridCapacityExceeded<br/>ChargePointFaulted<br/>PeakRiskDetected" --> N["Driften (Teams-webhook)"]
    DB -. "ETL (cold path)" .-> DW[("Datawarehouse<br/>stjerneskema")]
    DW --> PBI["Power BI"]
```

Koden følger **ports & adapters**: domænet (`app/domain`) er ren Python uden afhængighed af web-framework eller
database. API, database, ML-model, vejr og notifikation er adaptere, der kan udskiftes.

### Domænemodel

```mermaid
classDiagram
    direction LR
    class Site {
        <<Aggregate Root>>
        site_id
        site_type: SiteType
        grid_capacity: Power
        location: Location
        peak_plan: PeakPlan
        capacity_exceeded
        version
        start_session()
        end_session()
        register_meter_value()
        report_fault()
        apply_peak_plan()
        lift_peak_plan()
    }
    class ChargePoint {
        <<Entity>>
        charge_point_id
        max_power: Power
        vendor
        status
    }
    class ChargingSession {
        <<Entity>>
        session_id
        requested: Power
        allocated: Power
        measured: Power
        energy: Energy
        status
    }
    class Power { <<Value Object>> kw }
    class Energy { <<Value Object>> kwh }
    class Location { <<Value Object>> latitude longitude }
    class PeakPlan { <<Value Object>> peak_hours session_cap reason }
    class LoadForecastService { <<Domain Service>> forecast() }
    class PeakRiskPolicy { <<Domain Service>> assess() }
    class LoadForecast { <<Value Object>> points source model_version }
    class DomainEvent { <<Domain Event>> event_type payload causation_id }

    Site "1" *-- "1..*" ChargePoint
    Site "1" *-- "0..*" ChargingSession : aktive
    Site --> PeakPlan
    Site ..> DomainEvent : rejser
    LoadForecastService ..> LoadForecast : laver
    PeakRiskPolicy ..> PeakPlan : beslutter
    ChargingSession --> ChargePoint
```

**Invarianter** (håndhæves kun i aggregatet `Site`, se `app/domain/model.py`):
1. Summen af tildelt effekt overstiger aldrig nettilslutningens kapacitet.
2. Hver aktiv session får mindst 1,4 kW og aldrig mere, end den beder om.
3. En ladestander har højst én aktiv session, og en ladestander i fejl kan ikke starte en session.

Invariant 1 kræver, at alle aktive sessioner på et ladested ændres i samme transaktion. Derfor er sessionerne en
del af aggregatet, og samtidige ændringer fanges med **optimistisk låsning** (versionsnummer på `sites`).

### Datamodel (PostgreSQL)

```mermaid
erDiagram
    sites ||--o{ charge_points : har
    sites ||--o{ charging_sessions : har
    charge_points ||--o{ charging_sessions : bruges_af
    sites ||--o{ site_hourly_load : "måles pr. time"
    sites ||--o{ load_forecasts : "får prognoser"
    sites ||--o{ domain_events : "rejser"

    sites {
        string site_id PK
        string customer_id "reference til CRM"
        string site_type
        float grid_capacity_kw
        json peak_plan
        int version "optimistisk låsning"
    }
    charge_points {
        string charge_point_id PK
        string site_id FK
        float max_power_kw
        string status
    }
    charging_sessions {
        string session_id PK "OCPP transaktions-id"
        string site_id FK
        string charge_point_id FK "unik blandt aktive"
        string status
        float allocated_kw
        float energy_kwh
    }
    domain_events {
        int sequence PK
        string event_id UK
        string event_type
        string site_id
        string causation_id
        json payload
    }
    site_hourly_load {
        string site_id PK
        datetime hour_start PK
        float avg_kw
    }
    load_forecasts {
        string forecast_id PK "= LoadForecastCreated"
        string site_id
        string source "model eller fallback"
        json points
        json peak_plan
    }
```

`domain_events` er en **event log** (append-only), ikke event sourcing: den aktuelle tilstand ligger i tabellerne
ovenfor, og events bruges til sporbarhed (`causation_id`), notifikation, metrics og som datakilde for BI.

### Prognose → beslutning → handling

```mermaid
sequenceDiagram
    participant O as Driften
    participant A as REST API
    participant S as SmartChargingService
    participant F as LoadForecastService
    participant P as PeakRiskPolicy
    participant Site as Site (aggregat)
    participant DB as PostgreSQL
    O->>A: POST /sites/VE-CPH-02/forecasts
    A->>S: forecast_and_plan()
    S->>DB: timebelastning de seneste 5 uger
    S->>F: forecast(site, temperaturer, historik)
    F-->>S: LoadForecast (model eller fallback)
    S->>P: assess(site, forecast)
    P-->>S: PeakPlan (timer over 90 % af kapaciteten)
    S->>Site: apply_peak_plan() → maks. 11 kW pr. bil i spidslasttimerne
    S->>DB: LoadForecastCreated → PeakRiskDetected → PeakPlanApplied (causation-kæde)
    A-->>O: 201 prognose + spidslastplan
```

## Kom i gang

Kræver Python 3.12 (og Docker Desktop for hele stakken).

```bash
git clone https://github.com/afcollin/voltedge-smart-charging.git
cd voltedge-smart-charging
python data/generate.py               # syntetiske data (ca. 10 sekunder)
cp .env.example .env                  # Windows: copy .env.example .env
docker compose up -d --build          # API, PostgreSQL og Adminer
```

| Hvad | Adresse |
|---|---|
| Swagger (interaktiv API-dokumentation) | http://localhost:8000/docs |
| Health check | http://localhost:8000/health |
| Adminer (se databasen) | http://localhost:8080 – System *PostgreSQL*, Server `db`, Bruger `voltedge`, Adgangskode fra `.env`, Database `voltedge` |

Nøglerne står i `.env` (`DEVICE_API_KEY` og `OPERATOR_API_KEY`). Med `SEED_DEMO_DATA=true` indlæses seks
ladesteder og seks ugers belastningshistorik i en tom database.

Uden Docker (SQLite):

```bash
python -m venv .venv && .venv\Scripts\activate     # Mac/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:create_app --factory --reload
```

## API

| Metode | Endpoint | Nøgle | Formål |
|---|---|---|---|
| `POST` | `/api/v1/sites` | operator | Registrér ladested med ladestandere |
| `GET` | `/api/v1/sites`, `/api/v1/sites/{id}` | operator | Kapacitet, tildelt effekt, sessioner og spidslastplan |
| `GET` | `/api/v1/sites/{id}/sessions` | operator | Ladesessioner (filter: `status`) |
| `POST` | `/api/v1/sites/{id}/sessions` | device | Start session og få tildelt effekt (idempotent på `session_id`) |
| `POST` | `/api/v1/sites/{id}/sessions/{sid}/stop` | device | Afslut session og frigiv effekt |
| `POST` | `/api/v1/sites/{id}/meter-values` | device | Målt effekt (OCPP MeterValues) |
| `POST` | `/api/v1/sites/{id}/charge-points/{cp}/status` | device | Fejl eller klar igen (OCPP StatusNotification) |
| `POST` | `/api/v1/sites/{id}/forecasts` | operator | Belastningsprognose og spidslastbeslutning |
| `GET` | `/api/v1/sites/{id}/forecasts/latest` | operator | Seneste prognose |
| `GET` | `/api/v1/events` | operator | Domain events (filter: `site_id`, `event_type`) |
| `GET` | `/health` | – | Health check (database, miljø, model eller fallback) |

## Test

```bash
pytest --cov=app
```

| Testfil | Niveau | Hvad |
|---|---|---|
| `tests/test_domain.py` | unit | Invarianterne, fordelingsreglen, spidslastplan, fejl på ladestandere |
| `tests/test_forecasting.py` | unit | Features, ML-model, fallback, spidslastbeslutning |
| `tests/test_api.py` | integration | Hele flowet gennem API'et til databasen, idempotens, validering, causation-kæder |
| `tests/test_security.py` | integration | Adskilte nøgler, rate limiting, sikkerhedsheadere, sikre fejlbeskeder |
| `tests/test_concurrency.py` | integration | Optimistisk låsning: to instanser kan ikke bryde kapacitetsinvarianten |
| `tests/test_adapters.py` | integration | Seed, indlæsning af ML-model, vejr-API med fallback, webhook |
| `tests/test_postman.py` | struktur | Postman-collectionens mapper, variabler og tests på hvert kald |
| `tests/test_ml_train.py` | unit | Evalueringsmål, tidsbaseret split, prognosetemperatur |
| `tests/test_ml_model.py` | integration | Den gemte ML-model: kontrakt, `/health` og prognoser for demo-ladestederne |
| `tests/test_simulator.py` | integration | Simulatorens scenarie mod API'et: omfordeling, `SiteAtCapacity` for bil 8, genbrug og oprydning |

Lokalt kører integrationstestene mod SQLite. I pipelinen kører de mod en rigtig **PostgreSQL** (`TEST_DATABASE_URL`).

### API-test med Postman

`postman/VoltEdge.postman_collection.json` tester det kørende API udefra, sådan som en ladestander og driften
bruger det. Mapperne køres i rækkefølge:

| Mappe | Hvad den viser |
|---|---|
| 1. Health | API og database er oppe, og om prognosen kører på model eller fallback |
| 2. Ladesteder (driften) | Registrér et testladested (30 kW, tre ladestandere på 22 kW), list og hent det |
| 3. Session-flow | To biler beder om 22 kW: de får 15 kW hver. Den ene stopper: den anden får 22 kW (omfordeling). Til sidst stoppes den anden også |
| 4. Prognose og spidslast | Prognose for demo-ladestedet `VE-CPH-02`, seneste prognose og eventet `LoadForecastCreated` |
| 5. Fejl på ladestander | Fejl meldes, ladestanderen afviser sessioner (409), eventet `ChargePointFaulted`, klar igen |
| 6. Sikkerhed | Forkert nøgle → 401, device-nøgle på et operator-endpoint → 401, ugyldigt input → 422 |

Hvert kald har `pm.test` på statuskode og de centrale felter. Collectionen kan køres flere gange i træk mod
samme database: testladestedet får et nyt id ved hver kørsel (`PM-<tidsstempel>`), og de sessioner, den
starter, stopper den også selv. Mappe 4 kræver demodata (`SEED_DEMO_DATA=true`).

**I Postman:** importér collectionen og `postman/local.postman_environment.json`, vælg environmentet
*VoltEdge lokal* (`baseUrl`, `deviceKey`, `operatorKey` svarer til `.env.example`), start API'et, og kør
collectionen med *Run collection*.

**På kommandolinjen (Newman, kræver Node.js):**

```bash
npx newman run postman/VoltEdge.postman_collection.json -e postman/local.postman_environment.json
```

**I pipelinen** kører Newman efter smoke-testen i jobbet `build` mod Docker-stakken med CI-nøglerne. Fejler
et kald, stopper pipelinen, før der scannes (DAST) og publiceres. Resultatet gemmes som junit-rapport i
artifactet `postman-testresultat` på pipeline-kørslen.

### Simulator: en aften med spidslast

`simulator/simulate.py` spiller ladestandere, så smart charging kan ses i praksis (fx i videoen). Den bruger kun
Pythons standardbibliotek. Scenariet `evening-peak` opretter sit eget lille ladested `VE-SIM-01` (11 kW
nettilslutning, ti ladestandere på 11 kW) med operator-nøglen. Findes det allerede (409 `SiteAlreadyExists`),
genbruges det. Demo-ladestederne kan ikke fyldes: hver bil skal have mindst 1,4 kW, så 80 kW rækker til 57 biler.

Bilerne ankommer én ad gangen og beder om 11 kW. Ladestanderne sender målinger, og tildelingen udskrives efter
hver bil. Scenariet kræver mindst otte ledige ladestandere og stopper med en fejl, hvis der er færre:

| Bil | Tildelt pr. bil | Hvorfor |
|---|---|---|
| 1 | 11,0 kW | Hele nettilslutningen er ledig |
| 2 | 5,5 kW | 11 kW deles ligeligt (omfordeling) |
| 7 | 1,5 kW | 11 / 7 = 1,57 kW, rundet ned til 0,1 kW, så summen aldrig overstiger 11 kW |
| 8 | afvist (409 `SiteAtCapacity`) | 11 / 8 = 1,375 kW er under minimum 1,4 kW |

Til sidst kører bilerne igen, og effekten fordeles på de tilbageværende. Simulatoren rører kun sine egne
ladesessioner: deres id begynder med `SIM-`. Den stopper dem, den har startet, også hvis kørslen stopper halvvejs,
og ved starten stopper den `SIM-`-ladesessioner fra en tidligere kørsel, der blev afbrudt. Ladesessioner, den ikke
selv har startet, lader den være, så den kan køres igen og igen.

**Kør kun simulatoren mod lokal eller staging, aldrig mod production.** Testladestedet og dets ladesessioner
bliver liggende i databasen for altid, fordi API'et ikke har noget endpoint til at slette dem.

```bash
python simulator/simulate.py --url http://localhost:8000 \
    --device-key local-device-key --operator-key local-operator-key
```

Nøglerne kan også komme fra `DEVICE_API_KEY` og `OPERATOR_API_KEY` i miljøet, så de ikke står i
kommandolinjens historik. `--site` vælger et andet ladested, og `--scenario` vælger scenariet (i dag kun
`evening-peak`).

## CI/CD og miljøer

```mermaid
flowchart LR
    PR["Feature-branch<br/>→ pull request"] --> T["Lint + tests<br/>mod PostgreSQL"]
    PR --> SEC["gitleaks · bandit · pip-audit"]
    T --> B["Docker build · smoke test<br/>OWASP ZAP (DAST)"]
    SEC --> B
    B -- "merge til main" --> G["Image på ghcr.io<br/>sha-&lt;commit&gt;"]
    G --> STG["Staging<br/>(automatisk)"]
    STG -- "godkendelse" --> PROD["Production"]
```

| Miljø | Hvor | Konfiguration og adgang |
|---|---|---|
| dev | egen PC (Docker Compose eller SQLite) | `.env` (aldrig i git) |
| test | GitHub Actions | GitHub Secrets/CI-værdier, flygtig PostgreSQL og Docker-stak |
| staging | Azure Container Apps | Key Vault-referencer, egen database og egne nøgler. Deployes automatisk fra `main` |
| production | Azure Container Apps | Egen database og egne nøgler. Samme image som staging, men først efter godkendelse |

### Drift i Azure

Infrastrukturen er kode i `infra/main.bicep` (fælles ressourcer) og `infra/modules/environment.bicep` (ét miljø,
bruges til både staging og production). `infra/deploy.ps1` udruller den og sætter GitHub-variablerne.

```mermaid
flowchart LR
    GH["GitHub Actions<br/>environment: staging / production"] -- "OIDC (ingen adgangskoder)" --> MIG["id-voltedge-github"]
    MIG -- AcrPush --> ACR["Container Registry"]
    MIG -- "Contributor (kun app'en)" --> STG & PRD
    subgraph CAE["Container Apps-miljø (cae-voltedge)"]
        STG["ca-voltedge-staging<br/>0-2 instanser"]
        PRD["ca-voltedge-prod<br/>1-2 instanser"]
    end
    STG -- "id-voltedge-staging:<br/>kun staging-hemmeligheder" --> KV["Key Vault"]
    PRD -- "id-voltedge-prod:<br/>kun production-hemmeligheder" --> KV
    STG -- "rolle voltedge_staging" --> PG[("PostgreSQL<br/>voltedge_staging · voltedge_production")]
    PRD -- "rolle voltedge_production" --> PG
    STG & PRD -- stdout --> LA["Log Analytics"]
    PRD -- metrics --> AM["Azure Monitor-alarmer → e-mail"]
```

| Princip | Sådan |
|---|---|
| Hemmeligheder pr. miljø | Egne API-nøgler og egen databaserolle pr. miljø. Hver app-identitet har kun læseadgang til sit eget miljøs hemmeligheder (rolle på den enkelte hemmelighed) |
| Ingen adgangskoder i pipelinen | GitHub logger ind med OIDC (federeret identitet), kun fra GitHub Environments `staging` og `production` |
| Build once, deploy many | Samme image (`sha-<commit>`) testes i CI, deployes til staging og derefter til production |
| Godkendelse før production | GitHub Environment `production` kræver godkendelse (approval gate) fra en anden end den, der startede deployet (*prevent self-review*). Alle i gruppen kan godkende |
| Rollback | Hver deploy er en ny revision. `az containerapp update -n ca-voltedge-prod -g rg-voltedge-smart-charging --image <acr>/voltedge-smart-charging:sha-<forrige>` eller `git revert` på `main` |
| Database | PostgreSQL kører i polandcentral, fordi Azure manglede B1ms-kapacitet i francecentral og swedencentral (deploy.ps1 prøver regionerne i rækkefølge). Kun TLS og kun trafik fra Azure. `PUBLIC` har ikke CONNECT, så staging-rollen kan ikke nå production-databasen |

```powershell
az login
./infra/deploy.ps1 -InfraOnly    # database, Key Vault og identiteter (første gang)
./infra/deploy.ps1               # apps, når pipelinen har publiceret et image
```

**Branching:** GitHub Flow. Hver opgave på sin egen `feature/`-branch → pull request med grøn pipeline og
review fra et andet gruppemedlem → merge til den beskyttede `main`. Issues med acceptkriterier kobles til
PR'er med `Closes #n`. Arbejdsgangen for gruppen står i [CLAUDE.md](CLAUDE.md) og tidsplanen i [TIDSPLAN.md](TIDSPLAN.md).

### Logning, overvågning, fejlhåndtering og rollback

| Hensyn | Sådan | Mere |
|---|---|---|
| Logning | Én JSON-linje pr. hændelse på stdout med `request_id` (`app/logging_setup.py`), samlet i Log Analytics. Domain events gemmes append-only i `domain_events` og kan hentes på `GET /api/v1/events` | [drift.md 3.2](docs/drift.md#32-detektering) |
| Overvågning | Health probes på `/health` (API og database). Azure Monitor-alarmer i production ved 5xx-svar inden for 5 minutter og ved mere end 2 genstarter på 15 minutter, sendt som e-mail til driften. `GridCapacityExceeded`, `ChargePointFaulted` og `PeakRiskDetected` varsles i loggen og i driftens Teams-kanal, når en webhook er sat op (`app/notifier.py`) | [drift.md 3.2](docs/drift.md#32-detektering) |
| Fejlhåndtering | Brud på forretningsregler giver 404, 409 eller 422 med fejlens navn. Uventede fejl giver 500 uden interne detaljer, men med `request_id`, så fejlen kan findes i loggen. ML-modellen falder tilbage til et sæsonbaseret gennemsnit og vejr-API'et til normaltemperaturer | [Runbook 2 og 3](docs/drift.md#4-runbooks) |
| Robusthed | Optimistisk låsning med versionsnummer og ét nyt forsøg, så to instanser ikke kan overskride nettilslutningen sammen (`tests/test_concurrency.py`). Start af en ladesession er idempotent på `session_id`. Production kører på 1-2 instanser | [Domænemodel](#domænemodel) |
| Rollback | Hver deploy er en ny revision. Forrige image (`sha-<commit>`) kan sættes i drift igen, eller ændringen rulles tilbage med `git revert` på `main` | Tabellen ovenfor |
| Incidents | Roller (RACI), alvorsgrader, eskalering, post incident review og tre runbooks | [docs/drift.md](docs/drift.md) |

## Brug af AI i koden

Koden er udviklet med **agentic coding** i VS Code med to værktøjer:

| Værktøj | Brugt af | Til |
|---|---|---|
| [Claude Code](https://claude.com/claude-code) (model Claude Opus 5.5) | Andreas, Jonas, Jonathan og Oscar | Domæne, API, pipeline og Azure, ML-modellen, KPI'er og governance, Postman, simulator og drift, Power BI |
| [Codex](https://openai.com/codex) (OpenAI) | Simon | Datawarehouse og ETL (`analytics/etl.py`, PR #17 og #22) |

Arbejdsgangen:

- Hver opgave er et GitHub-issue med acceptkriterier. Issuet er agentens opgavebeskrivelse.
- Gruppemedlemmet, der står som forfatter på en commit, har selv drevet agenten fra sin egen GitHub-konto,
  kørt testene og fået ændringen forklaret (se [CLAUDE.md](CLAUDE.md)). Commits lavet med en agent har
  `Co-Authored-By: Claude` eller `Co-Authored-By: Codex`, så det fremgår af historikken, hvad agenten har
  bidraget med. Én af Simons commits mangler linjen, men hans pull requests oplyser, at Codex er brugt.
- Alt AI-genereret kode er kontrolleret med automatiske tests (unit, integration mod PostgreSQL, sikkerhed),
  lint, SAST/SCA/DAST i pipelinen og review fra et andet gruppemedlem før merge.
- ML-modellen i løsningen (belastningsprognosen) er en del af den faglige besvarelse og beskrives i rapporten,
  ikke i AI-deklarationen.

## Data

Eksamensopgaven tillader syntetiske data. `data/generate.py` simulerer 23 måneders drift (januar 2025 –
november 2026) for seks fiktive ladesteder: ankomster efter kundetype og døgn, vækst i elbiler, smart charging
med samme fordelingsregel som domænet, fejl på ladestandere og priser. Temperaturerne er **rigtige målinger** fra
[Open-Meteo](https://open-meteo.com) (CC BY 4.0), så sammenhængen mellem kulde og ladebehov er realistisk.
`data/external/weather_forecast_hourly.csv` er de prognoser, Open-Meteo lavede dagen før (Previous Runs API,
`temperature_2m_previous_day1`, CC BY 4.0) for juli-november 2026. Evalueringen af ML-modellen bruger dem, fordi
man i drift kun kender en vejrprognose (hentes igen med `python -m ml.train --hent-vejrprognoser`).
Alle kunde- og stednavne er opdigtede.

## Analytics og BI

Analysedelen er en **uafhængig cold path**: den læser kildedata og eksterne data, ikke API'et, så dashboardet
virker, selv om den operationelle løsning er nede.

```bash
python -m analytics.etl     # bronze → silver → gold i analytics/warehouse/
```

- **Datawarehouse** ([analytics/README.md](analytics/README.md)): ETL i tre lag (bronze, silver, gold) til et
  stjerneskema med `dim_date`, `dim_site`, `dim_charge_point`, `fact_session`, `fact_site_hour` og `fact_fault`.
  Spotpriser fra Energi Data Service og temperaturer fra Open-Meteo kobles på timeniveau. Rækker med fejl havner i
  karantæne, og hver faktatabel afstemmes, før gold udskiftes.
- **KPI'er** ([docs/kpi.md](docs/kpi.md)): fælles definitioner af fx spidslasttime og oppetid og seks KPI'er med
  DAX: udnyttelse af nettilslutningen, spidslasttimer, mistede ankomster, oppetid mod SLA, leveret energi og
  omsætning og energiomkostning ved spotpris.
- **Power BI-dashboard** ([analytics/powerbi/README.md](analytics/powerbi/README.md)): to sider,
  *Ledelsesoverblik* og *Kapacitet og spidslast*, gemt som Power BI Project (tekstfiler i Git). Begge sider kan
  ses uden Power BI i [docs/figurer/powerbi-dashboard.pdf](docs/figurer/powerbi-dashboard.pdf).

![Power BI: Kapacitet og spidslast](docs/figurer/powerbi-kapacitet-og-spidslast.png)

## Dokumentation

| Dokument | Indhold |
|---|---|
| [docs/kpi.md](docs/kpi.md) | Fælles definitioner, seks KPI'er med DAX, datagrundlag og kontrolværdier |
| [analytics/README.md](analytics/README.md) | Datawarehouse og ETL: datakilder og lineage, grain og relationer, datakvalitet og afstemning |
| [analytics/powerbi/README.md](analytics/powerbi/README.md) | Power BI-dashboardet: brugere, beslutninger, datamodel og opdatering |
| [ml/evaluering.md](ml/evaluering.md) | ML-modellen: data og opdeling, modeller, evaluering i kroner og valg af kvantil |
| [docs/modelkort.md](docs/modelkort.md) | Modelkort: formål, features, resultater, bias, begrænsninger, risikoklasse, drift og gentræning |
| [docs/governance.md](docs/governance.md) | Dataejerskab, datakvalitet, GDPR, AI-forordningen og NIS2 |
| [docs/drift.md](docs/drift.md) | Overdragelse til drift: RACI, incident management og runbooks |
| [CLAUDE.md](CLAUDE.md) og [TIDSPLAN.md](TIDSPLAN.md) | Gruppens arbejdsgang med Claude Code og tidsplanen |

## Projektstruktur

```
app/domain/      domænemodel: aggregat, entiteter, value objects, events, domain services
app/             application service, API, persistering, adaptere (ML, vejr, notifikation), sikkerhed
data/            datagenerator, eksterne vejrdata og demodata
ml/              træning og evaluering af ML-modellen (resultater i ml/evaluering.md)
models/          trænet ML-model (load_forecast.joblib), beskrevet i docs/modelkort.md
tests/           unit-, integrations-, sikkerheds-, samtidigheds- og adaptertests
postman/         Postman-collection og lokalt environment (API-test, køres med Newman i pipelinen)
simulator/       simulerer ladestandere på et ladested (scenariet evening-peak)
analytics/       datawarehouse (ETL til gold-tabeller) og Power BI-dashboardet i analytics/powerbi
docs/            KPI'er, governance, drift og runbooks, modelkort og figurer
infra/           Bicep og udrulningsscript til Azure
.github/         CI/CD, deploy pr. miljø, issue- og PR-skabeloner, Dependabot
```

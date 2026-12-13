# Drift og overdragelse – Load Management

Dokumentet beskriver, hvordan Load Management (smart charging) overdrages fra udviklingsteamet til drift: hvem
der har ansvaret for hvad (RACI), hvordan en incident håndteres, og hvad driften konkret gør i de tre mest
sandsynlige situationer (runbooks). Det hører til rapportens afsnit 5 (drift og overdragelse).

VoltEdge har i dag problemet, at incident-håndtering ofte kræver manuel indsats (casen A4.3 *Skalering og
driftsstabilitet*, der også nævner spidsbelastning og manglende standard for logning, metrics og alarmer). Løsningen tager
fat i det på tre måder: hændelser, der kræver handling, opdages automatisk og sendes til driften
(`app/notifier.py`), alle kald og hændelser logges struktureret, så de kan søges i Log Analytics, og hvert
almindeligt problem har en runbook med faste trin.

Processen bygger på Atlassians *Incident Management Handbook* og følger princippet *you build it, you run it*:
udviklingsteamet har tilkaldevagt for selve platformen, mens drift/NOC overvåger døgnet rundt og tager første
reaktion.

## 1. Overdragelsen

Løsningen er klar til at blive overdraget til drift, når punkterne herunder er opfyldt. Punkterne er
udviklingsteamets ansvar, og drift/NOC godkender overdragelsen.

| Punkt | Hvor | Status |
|---|---|---|
| Samme image i staging og production, udrullet af pipelinen | `.github/workflows/ci-cd.yml`, `deploy.yml` | På plads |
| Infrastruktur som kode, hemmeligheder i Key Vault | `infra/main.bicep`, `infra/modules/environment.bicep` | På plads |
| Health check, som Container Apps bruger til liveness og readiness | `GET /health` | På plads |
| Alarmer i Azure Monitor: serverfejl og genstarter | `alert-voltedge-prod-serverfejl`, `alert-voltedge-prod-genstarter` | På plads |
| E-mail fra alarmerne til driften | action group `ag-voltedge-drift` (parameteren `alertEmail`) | **Skal ændres**: `infra/deploy.ps1` sætter `alertEmail` til den, der udruller. Den skal pege på driftens postkasse |
| Varsler om hændelser til driftens Teams-kanal | `NOTIFY_WEBHOOK_URL` på Container App'en | **Mangler**: sættes ikke i Bicep i dag, så varslerne kun står i loggen |
| Strukturerede logs i Log Analytics | `log-voltedge-…`, tabellen `ContainerAppConsoleLogs_CL` | På plads |
| Runbooks og incident-proces | dette dokument | På plads |
| Issue-skabeloner til incident og post incident review | `.github/ISSUE_TEMPLATE/` | På plads |
| ML-modellen udrullet, så prognosen ikke kører på fallback | `models/load_forecast.joblib` (issue #2) | På plads: `/health` viser `model:<version>` |
| Driftens API-nøgle (`X-Operator-Key`) udleveret til NOC | Key Vault: `production-operator-api-key` | Ved overdragelsen |

## 2. Roller og ansvar (RACI)

**R** = udfører, **A** = har det endelige ansvar (én pr. række), **C** = bliver spurgt, **I** = bliver informeret.

| Aktivitet | Udviklingsteamet | Drift/NOC 24/7 | Product owner | Sikkerhed | Kunden (ladestedets ejer) |
|---|---|---|---|---|---|
| Overdragelse til drift (punkterne i afsnit 1) | R | A | C | C | – |
| Udrulning til staging (automatisk fra `main`) | A/R | I | I | – | – |
| Godkendelse af udrulning til production | R | C | A | C | – |
| Overvågning døgnet rundt (alarmer, `/health`, varsler) | C | A/R | – | – | – |
| Første reaktion og kvittering på en alarm | I | A/R | – | – | – |
| Fejlretning i kode og infrastruktur (SEV1-2) | R | A | I | C | – |
| Rollback til forrige image | R | A | I | – | – |
| `GridCapacityExceeded`: find ladestanderen og få den begrænset | C | A/R | I | – | R |
| Servicebesøg på en ladestander i fejl (`ChargePointFaulted`) | – | A | – | – | R |
| Kommunikation til kunden under en incident | C | R | A | – | I |
| Underretning af myndigheden ved en væsentlig hændelse (NIS2, afsnit 3.5) | C | C | A | R | – |
| Prognose i fallback: ny eller rettet ML-model | A/R | I | C | – | – |
| Mistænkelig adgang (mange 401/429) og rotation af API-nøgler | R | C | I | A | – |
| Post incident review og opfølgende tiltag | R | R | A | C | I |
| Ændring af forretningsregler (fx 90 %-grænsen eller SLA'en) | R | C | A | – | C |

Kunden er ladestedets ejer, fx boligforeningen eller parkeringsoperatøren. Kunden har sin egen servicepartner
til ladestanderne og er derfor R på det fysiske arbejde, mens VoltEdges drift har ansvaret for at få det gjort.

## 3. Incident management

### 3.1 To slags hændelser

| Niveau | Hvad er en incident? | Hvem reagerer først? |
|---|---|---|
| **Ladestedet** (det, produktet styrer) | En hændelse i domænet, der kræver handling: `GridCapacityExceeded`, `ChargePointFaulted` | Drift/NOC |
| **Platformen** (det, produktet kører på) | API'et, databasen eller ML-modellen svigter, så effektstyringen ikke virker eller virker dårligere | Drift/NOC, der eskalerer til udviklingsteamets vagt |

En incident på platformen er den alvorligste: kan ladestanderne ikke nå API'et, kan der hverken startes
ladesessioner eller fordeles effekt.

`PeakRiskDetected` er ikke en incident, men et varsel til information: prognosen forventer spidslast, og
spidslastplanen er allerede anvendt automatisk, så effekten pr. bil begrænses i de kommende timer. Driften skal
ikke gøre noget, men kan informere kunden, hvis der er mange spidslasttimer på samme ladested.

### 3.2 Detektering

Målet er at opdage fejl, før kunden gør (lav MTTD).

| Kilde | Hvad den fanger | Hvor |
|---|---|---|
| Azure Monitor `alert-voltedge-prod-serverfejl` | Mindst ét 5xx-svar inden for 5 minutter (Azure-severity 1, ikke det samme som SEV1) | Production, e-mail via `ag-voltedge-drift` |
| Azure Monitor `alert-voltedge-prod-genstarter` | Mere end 2 genstarter inden for 15 minutter (Azure-severity 2) | Production, e-mail via `ag-voltedge-drift` |
| Health probes på `/health` | API eller database svarer ikke. Container Apps tager instansen ud af drift og genstarter den | Staging og production |
| Varsler fra `app/notifier.py` | `GridCapacityExceeded`, `ChargePointFaulted` og `PeakRiskDetected` (til information), så snart de er gemt | Loggen altid, Teams-kanalen når `NOTIFY_WEBHOOK_URL` er sat |
| Log Analytics (KQL) | Kald med statuskode og `request_id` (`HTTP-request`), uventede fejl (`Uventet fejl`), domain events, prognoser i fallback, afviste nøgler | Arbejdsområdet `log-voltedge-…` |
| `GET /api/v1/events` | Hændelsesloggen for et ladested (`X-Operator-Key`) | API'et |

Appen skriver én JSON-linje pr. hændelse på stdout (`app/logging_setup.py`). Container Apps sender linjen til
Log Analytics, hvor den står i kolonnen `Log_s` i tabellen `ContainerAppConsoleLogs_CL`. Platformens egne
hændelser (genstarter, probes, nye revisioner) står i `ContainerAppSystemLogs_CL`. Container App'en hedder
`ca-voltedge-prod` i production og `ca-voltedge-staging` i staging.

To ting er vigtige, når loggen søges igennem (`audit_log` og `handle_unexpected_error` i `app/main.py`):

- Vellykkede kald til `/health` og `/metrics` logges ikke, så de ikke drukner de rigtige kald. Fejlende
  health checks (503) logges.
- En uventet fejl (500) skrives **ikke** som en `HTTP-request`-linje, men kun som `Uventet fejl` på niveau ERROR med
  `path` og `request_id` og uden `status_code`. En søgning efter 5xx skal derfor have begge med (runbook 3, trin 2).

### 3.3 Alvorsgrad

| Grad | Kriterium | Eksempler fra løsningen | Reaktion |
|---|---|---|---|
| **SEV1** | Effektstyringen virker ikke, eller et ladested risikerer at falde ud | API'et nede eller `/health` svarer 503 (database utilgængelig). `GridCapacityExceeded`, der varer over 15 minutter eller rammer flere ladesteder | Kvittering inden for 15 minutter, døgnet rundt. Alle roller udpeges |
| **SEV2** | Forringet service eller risiko for kunden | Enkelte 5xx-svar. `GridCapacityExceeded` på ét ladested. Flere ladestandere i fejl på samme ladested. Mange afviste nøgler (401) | Kvittering inden for 1 time, døgnet rundt |
| **SEV3** | Begrænset påvirkning | Én ladestander i fejl (`ChargePointFaulted`): de øvrige får effekten. Prognose i fallback: ladestyringen virker, men spidslastplanen bygger på et sæsongennemsnit | Næste arbejdsdag. Servicebesøg efter kundens SLA |

Er man i tvivl, vælges den højeste grad. Graden kan sænkes senere.

### 3.4 Forløbet

1. **Detektér** og opret et issue med skabelonen *Incident* (GitHub → Issues → New issue).
2. **Åbn en kommunikationskanal**: én Teams-kanal pr. SEV1- og SEV2-incident, så al koordinering sker ét sted.
3. **Vurdér** påvirkning og alvorsgrad (afsnit 3.3).
4. **Kommunikér** til interessenterne (afsnit 3.6).
5. **Eskalér** efter behov (afsnit 3.5).
6. **Uddelegér** rollerne: incident manager, tech lead og kommunikationsansvarlig.
7. **Løs**: genopret servicen først (fx med rollback til forrige image), og find rodårsagen bagefter. Brug
   runbooks'ene i afsnit 4.
8. **Luk** issuet med tidspunkterne for start, detektering, kvittering og løsning (de bruges til KPI'erne).
9. **Post incident review** for SEV1 og SEV2 (afsnit 3.7).

| Rolle | Ansvar | Hvem |
|---|---|---|
| Incident manager | Leder forløbet, træffer beslutninger, eskalerer | Vagthavende i drift/NOC |
| Tech lead | Finder årsagen og retter fejlen | Udvikleren på vagt fra udviklingsteamet |
| Kommunikationsansvarlig | Informerer kunder og ledelse | Drift/NOC. Ved SEV1-2 godkender product owner beskederne (RACI: drift/NOC er R, product owner A) |

### 3.5 Eskalering

| Trin | Til | Hvornår |
|---|---|---|
| 1 | Vagthavende i drift/NOC | Alle alarmer og varsler |
| 2 | Udviklingsteamets vagt (tech lead) | Platformen svigter (5xx, `/health`, fallback), eller runbooken løser ikke problemet inden for 30 minutter |
| 3 | Product owner | SEV1, eller når kunder skal informeres om en SEV2 |
| 4 | Eksterne: Azure-support, ladestanderens leverandør eller kundens servicepartner | Fejlen ligger uden for VoltEdges kode, fx i PostgreSQL-tjenesten eller i en ladestanders firmware |
| 5 | Sikkerhed og product owner, som underretter myndigheden (Energistyrelsen) | Hændelsen kan være **væsentlig** efter NIS2, fx en SEV1, der rammer mange ladesteder, eller et brud på sikkerheden. Fristerne løber fra, VoltEdge får kendskab til hændelsen |

**Underretning efter NIS2.** Vi lægger til grund, at VoltEdge som operatør af ladestationer er omfattet af NIS2.
Det afhænger også af virksomhedens størrelse, som casen ikke oplyser (se `docs/governance.md`, afsnit 5). Ved en
væsentlig hændelse gælder fristerne i artikel 23:

1. **Tidlig varsling inden for 24 timer**: hvad er sket, og kan det skyldes et angreb?
2. **Hændelsesunderretning inden for 72 timer**: første vurdering af alvor, påvirkning og årsag.
3. **Endelig rapport senest en måned efter**: rodårsag og tiltag. Post incident review'et (afsnit 3.7) er grundlaget.

Vurderingen af, om hændelsen er væsentlig, og hvert tidspunkt for underretningen noteres i incident-issuet.

### 3.6 Kommunikation

- **Internt**: Teams-kanalen og incident-issuet er den fælles sandhed. Tidslinjen opdateres i issuet undervejs.
- **Eksternt**: ladestedets ejer informeres ved SEV1 og SEV2, der rammer deres ladested, og ved fejl, der påvirker
  SLA'en.
- **Hver besked svarer på**: Hvad er påvirkningen? Hvilke ladesteder er ramt? Kender vi årsagen? Hvornår forventer
  vi at være oppe? Hvornår kommer næste opdatering?
- Når incidenten er løst, sendes en afsluttende besked, der siger klart, at den er løst.

### 3.7 Post incident review (PIR)

- Holdes senest 5 arbejdsdage efter en SEV1- eller SEV2-incident med skabelonen *Post Incident Review*.
- **Blameless**: vi spørger, hvorfor systemet tillod fejlen, og ikke hvem der lavede den. Ellers skjuler folk fejl.
- Rodårsagen findes med 5 × hvorfor. Hvert tiltag bliver et issue med ejer og deadline.
- *Never have the same incident twice*: et typisk tiltag er en test, der genskaber fejlen, så pipelinen stopper
  den næste gang, og en alarm, der havde opdaget den hurtigere.

### 3.8 KPI'er

KPI'erne bruger **samme definition af nedetid** som `docs/kpi.md`: nedetid er tiden fra en fejl begynder, til
servicen er genoprettet. For en ladestander er det fra `ChargePointFaulted` til `ChargePointRecovered` (feltet
`downtime_minutes`). For platformen siger `docs/kpi.md` kun, at nedetiden måles i driften og
rapporteres for sig. Start og slut er derfor **vores egen definition**: nedetiden begynder ved det første 5xx-svar
eller den første fejlende `/health`, og den slutter ved det sidste, når der er gået 15 minutter uden nye, og
`/health` svarer 200 (samme kriterium som runbook 3, trin 6). De 15 minutters bekræftelse tælles ikke med. Begge
regnes i minutter, døgnet rundt, uden undtagelse for planlagt vedligehold.

| KPI | Definition | Ladestander | Platform |
|---|---|---|---|
| **MTTD** (mean time to detect) | Gennemsnitlig tid fra fejlen begynder, til den er opdaget | 0 pr. definition: nedetiden regnes fra ladestanderens egen fejlmelding (`ChargePointFaulted`) | Alarmtidspunkt minus starttidspunkt (fra PIR) |
| **MTTA** (mean time to acknowledge) | Gennemsnitlig tid fra detektering, til nogen har taget ansvaret | Fra varslet, til incident-issuet er kvitteret | Fra alarmen, til incident-issuet er kvitteret |
| **MTTR** (mean time to recovery) | Gennemsnitlig nedetid pr. fejl: fra fejlen begynder, til servicen er genoprettet | Gennemsnit af `downtime_minutes` | Gennemsnit af platformens nedetid pr. incident |
| **MTBF** (mean time between failures) | Driftstid divideret med antal fejl i perioden. Højere er bedre | (Ladestander-minutter − nedetid) / antal fejl | (Minutter i perioden − nedetid) / antal incidents |

To begrænsninger skal stå åbent:

- **MTTD for en ladestander** måler ikke, hvor hurtigt vi opdager fejl, for nedetiden begynder, når ladestanderen
  selv melder fejl. En ladestander, der går offline uden at melde fejl, opdages slet ikke af løsningen i dag. Det
  kræver et tiltag, fx en alarm, når en ladestander med en aktiv ladesession holder op med at sende målinger.
- **MTTA** kan kun regnes ud fra det, vagten skriver i incident-issuet, for løsningen registrerer ikke
  kvitteringen selv. *Kvitteret* betyder, at incident-issuet har fået en ansvarlig (assignee). GitHub gemmer
  tidspunktet i issuets historik.

Med samme definition hænger tallene sammen med oppetiden i `docs/kpi.md` (KPI 4): oppetid =
MTBF / (MTBF + MTTR). Det er en eksakt lighed: med nedetiden D, de mulige minutter T og n fejl er
MTBF / (MTBF + MTTR) = ((T − D) / n) / (T / n) = 1 − D / T. Ladestedets oppetid kan altså forbedres på to måder: færre fejl (højere MTBF) eller hurtigere
reparation (lavere MTTR). Målet for oppetiden er kontraktens SLA (97,5 % eller 99,0 % pr. kvartal).

For platformen foreslår vi et SLO på 99,5 % tilgængelighed pr. måned *(forslag)*. Det giver et error budget på
ca. 3,6 timers nedetid om måneden.

## 4. Runbooks

Kaldene bruger driftens nøgle. Sæt først:

```bash
API=https://<fqdn>          # az containerapp show -n ca-voltedge-prod -g rg-voltedge-smart-charging --query properties.configuration.ingress.fqdn -o tsv
KEY=<operator-nøgle>        # fra Key Vault: production-operator-api-key
```

KQL-forespørgslerne køres i Log Analytics-arbejdsområdet `log-voltedge-…` (Azure-portalen → Logs). Skift
`ca-voltedge-prod` ud med `ca-voltedge-staging` for staging.

### Runbook 1: GridCapacityExceeded

**Hvad er sket?** Ladestandernes målte effekt (OCPP MeterValues) er tilsammen større end ladestedets
nettilslutning. Det opdages i `Site.register_meter_value()` i `app/domain/model.py`, som rejser eventet
`GridCapacityExceeded` én gang pr. overskridelse. Den typiske årsag er en ladestander, der ikke overholder den
effekt, den har fået tildelt (casen A4.1). Fortsætter overskridelsen, kan hovedsikringen springe, og så er hele
ladestedet ude.

**Alvorsgrad:** SEV2. SEV1, hvis det varer over 15 minutter eller rammer flere ladesteder.

1. **Bekræft og find ladestanderen.** `capacity_exceeded` er `true`. Målt og tildelt effekt står på
   ladesessionerne i `active_sessions`, ikke på ladestanderne: den ladesession, der bruger for meget, har
   `measured_kw` større end `allocated_kw`, og dens `charge_point_id` er ladestanderen:
   ```bash
   curl -s "$API/api/v1/sites/<site_id>" -H "X-Operator-Key: $KEY"
   ```
2. **Se hændelsen** med målt effekt og kapacitet. `charge_point_id` i eventet er den ladestander, hvis måling
   fik summen over grænsen. Det er ikke nødvendigvis den, der bruger for meget, så brug trin 1 til at finde den:
   ```bash
   curl -s "$API/api/v1/events?site_id=<site_id>&event_type=GridCapacityExceeded&limit=5" -H "X-Operator-Key: $KEY"
   ```
3. **Se, om det er sket før** på samme ladested (`maalt_paa` er ladestanderen, hvis måling udløste eventet):
   ```kql
   ContainerAppConsoleLogs_CL
   | where TimeGenerated > ago(7d)
   | where ContainerAppName_s == "ca-voltedge-prod"
   | extend log = parse_json(Log_s)
   | where tostring(log.event_type) == "GridCapacityExceeded" and tostring(log.logger) == "app.notifier"
   | extend msg = tostring(log.msg)
   | project TimeGenerated,
             site_id = tostring(log.site_id),
             maalt_paa = extract(@"/([A-Z0-9-]+):", 1, msg),
             measured_total_kw = todouble(extract(@"measured_total_kw=([0-9.]+)", 1, msg)),
             grid_capacity_kw = todouble(extract(@"grid_capacity_kw=([0-9.]+)", 1, msg))
   | order by TimeGenerated desc
   ```
4. **Afhjælp.** Kontakt ladestedets ejer eller servicepartner, så ladestanderen begrænses eller slukkes lokalt.
   Gentager det sig for samme leverandør, informeres product owner (leverandørvariation, casen A4.1).
5. **Bekræft, at det er løst.** Få servicepartneren til at bekræfte, at ladestanderen er begrænset eller slukket,
   og se i trin 1, at de nye målinger tilsammen er under kapaciteten. `capacity_exceeded` skifter først til
   `false` ved næste måling, og der kommer ikke et særskilt event for det. Slukkes ladestanderen, kommer der ingen
   ny måling, og flaget bliver stående på `true`, selv om problemet er løst.

### Runbook 2: Prognose i fallback

**Hvad er sket?** `LoadForecastService` i `app/domain/forecasting.py` kunne ikke bruge ML-modellen og har lavet
prognosen med fallback (`SeasonalNaiveForecaster`, et sæsongennemsnit af historikken). Ladestyringen virker
stadig, og `PeakRiskPolicy` beslutter stadig spidslastplanen, men på et dårligere grundlag. Der er to årsager:

| `fallback_reason` | Betydning |
|---|---|
| `ingen model indlæst` | Modelfilen findes ikke i imaget, eller den kunne ikke indlæses ved opstart |
| `modelfejl: <fejltype>` | Modellen er indlæst, men fejlede på netop denne prognose |

**Alvorsgrad:** SEV3. ML-modellen fra issue #2 er udrullet, så fallback er en afvigelse, der skal undersøges.

1. **Tjek health.** Ved `ingen model indlæst` viser `/health` `"model": "fallback"` i stedet for
   `"model": "model:<version>"`. Ved `modelfejl` er modellen indlæst, så `/health` viser stadig `model:<version>`.
   Kun trin 2 viser begge årsager:
   ```bash
   curl -s "$API/health"
   ```
2. **Find årsagen og omfanget:**
   ```kql
   ContainerAppConsoleLogs_CL
   | where TimeGenerated > ago(7d)
   | where ContainerAppName_s == "ca-voltedge-prod"
   | extend log = parse_json(Log_s)
   | where tostring(log.msg) == "Prognose lavet med fallback"
   | summarize prognoser = count(), seneste = max(TimeGenerated)
       by fallback_reason = tostring(log.error), site_id = tostring(log.site_id)
   ```
3. **Ved `ingen model indlæst`:** se, hvad appen meldte ved opstart (`app/ml_adapter.py`):
   ```kql
   ContainerAppConsoleLogs_CL
   | where TimeGenerated > ago(7d)
   | where ContainerAppName_s == "ca-voltedge-prod"
   | extend log = parse_json(Log_s)
   | where tostring(log.logger) == "app.ml_adapter"
   | project TimeGenerated, RevisionName_s, msg = tostring(log.msg), exception = tostring(log.exception)
   | order by TimeGenerated desc
   ```
   *Ingen ML-model fundet* betyder, at `models/load_forecast.joblib` ikke kom med i imaget. *Kunne ikke indlæse
   ML-modellen* betyder, at filen findes, men ikke passer til koden. Det skyldes typisk, at kontrakten `FEATURES` i
   `app/domain/forecasting.py` eller modelfilens format i `app/ml_adapter.py` er ændret uden ny træning:
   `load_model()` sammenligner modellens features med `FEATURES` ved opstart og afviser modellen, hvis de er
   forskellige. Eskalér til udviklingsteamet.
4. **Ved `modelfejl`:** modellen er indlæst, men fejlede, da den skulle lave netop denne prognose, fx på grund af
   uventede inputværdier eller en fejl i modellens bibliotek. Exception-typen står i `fallback_reason` (trin 2).
   Sker det for alle prognoser, eskaleres til udviklingsteamet.
5. **Afhjælp.** Rul tilbage til det seneste image, hvor `/health` viste en model, eller udrul en rettet model
   gennem pipelinen. Rollback:
   ```bash
   az containerapp update -n ca-voltedge-prod -g rg-voltedge-smart-charging --image <acr>.azurecr.io/voltedge-smart-charging:sha-<forrige>
   ```
6. **Bekræft.** `/health` viser `model:<version>`, og en ny prognose (`POST /api/v1/sites/<site_id>/forecasts`)
   har `"source": "model"`.

### Runbook 3: API'et svarer 5xx

**Hvad er sket?** API'et har svaret med en serverfejl, og alarmen `alert-voltedge-prod-serverfejl` er gået. Er
fejlen uventet, har klienten fået en generisk besked og et `request_id` (også i headeren `X-Request-ID`), mens
detaljerne står i loggen. Svarer `/health` 503, kan API'et ikke nå databasen.

**Alvorsgrad:** SEV1, hvis `/health` fejler, eller de fleste kald fejler. Ellers SEV2.

1. **Tjek health:**
   ```bash
   curl -s -w " %{http_code}\n" "$API/health"
   ```
   | Svar | Betydning | Næste trin |
   |---|---|---|
   | 200 og `"status": "ok"` | API og database kører. Fejlen ligger i enkelte kald | Trin 2 |
   | 503 og `"database": "unavailable"` | API'et kører, men kan ikke nå PostgreSQL | Trin 4 |
   | Intet svar | Containeren kører ikke, eller den genstarter | Trin 5 |
2. **Find de kald, der fejler, og hvornår det begyndte:**
   ```kql
   ContainerAppConsoleLogs_CL
   | where TimeGenerated > ago(1h)
   | where ContainerAppName_s == "ca-voltedge-prod"
   | extend log = parse_json(Log_s)
   | where (tostring(log.msg) == "HTTP-request" and toint(log.status_code) >= 500)
        or tostring(log.msg) == "Uventet fejl"
   // en uventet fejl logges kun som "Uventet fejl" uden statuskode, men klienten fik 500
   | extend status_code = iff(tostring(log.msg) == "Uventet fejl", 500, toint(log.status_code))
   | summarize fejl = count(), foerste = min(TimeGenerated), seneste = max(TimeGenerated)
       by path = tostring(log.path), status_code
   | order by fejl desc
   ```
3. **Find selve fejlen** (exception), evt. for det `request_id`, en kunde har oplyst:
   ```kql
   ContainerAppConsoleLogs_CL
   | where TimeGenerated > ago(1h)
   | where ContainerAppName_s == "ca-voltedge-prod"
   | extend log = parse_json(Log_s)
   | where tostring(log.level) == "ERROR"
   // | where tostring(log.request_id) == "<request_id>"
   | project TimeGenerated, RevisionName_s, request_id = tostring(log.request_id), path = tostring(log.path),
             msg = tostring(log.msg), exception = tostring(log.exception)
   | order by TimeGenerated desc
   ```
4. **Database utilgængelig:** tjek PostgreSQL-serveren `psql-voltedge-…` i Azure-portalen (status, CPU,
   forbindelser) og hemmeligheden `production-database-url` i Key Vault. Kontakt Azure-support, hvis serveren er
   nede.
5. **Genstarter og nye revisioner:**
   ```kql
   ContainerAppSystemLogs_CL
   | where TimeGenerated > ago(1h)
   | where ContainerAppName_s == "ca-voltedge-prod"
   | project TimeGenerated, RevisionName_s, Type_s, Reason_s, Log_s
   | order by TimeGenerated desc
   ```
   Begyndte fejlene lige efter en ny revision, så rul tilbage til det forrige image (kommandoen i runbook 2,
   trin 5) og find rodårsagen bagefter.
6. **Bekræft.** `/health` svarer 200, forespørgslen i trin 2 viser ingen nye 5xx-svar i 15 minutter, og alarmen er
   gået tilbage til normal. Notér tidspunktet i incident-issuet (MTTR).

## 5. Issue-skabeloner

| Skabelon | Bruges | Fil |
|---|---|---|
| Incident | Så snart en incident er detekteret (afsnit 3.4, trin 1) | `.github/ISSUE_TEMPLATE/incident.yml` |
| Post Incident Review | Senest 5 arbejdsdage efter en SEV1 eller SEV2 (afsnit 3.7) | `.github/ISSUE_TEMPLATE/post-incident-review.yml` |

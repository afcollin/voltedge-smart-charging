# KPI-definitioner og DAX-mål

KPI'erne er grundlaget for Power BI-dashboardet (issue #9) og beregnes på gold-tabellerne i datawarehouset
(issue #3). Dokumentet fastlægger **én** definition pr. nøgletal, så drift, kundeansvarlige og ledelse taler om
det samme tal. Det hører til rapportens afsnit 6 (BI og KPI'er).

Dashboardet skal besvare tre spørgsmål:

| Niveau | Spørgsmål | KPI'er |
|---|---|---|
| Taktisk | Hvilke ladesteder har brug for større nettilslutning eller flere ladestandere? | 1, 2 og 3 |
| Taktisk | Overholder vi SLA'en (oppetid) over for kunden? | 4 |
| Strategisk | Hvordan udvikler efterspørgslen sig, og hvad koster spidslast os? | 5 og 6 |

## 1. Fælles definitioner

Uden fælles definitioner får hver afdeling sit eget tal for "nedetid" og "spidslast" (forløb 5, dag 6). Disse to
definitioner gælder derfor i både kode, datawarehouse, dashboard og rapport.

### Spidslast

> En **spidslasttime** er en klokketime, hvor ladestedets leverede effekt i gennemsnit er **over 90 % af
> nettilslutningens kapacitet**: `delivered_kw > 0,9 × grid_capacity_kw`.

- Grænsen er den samme, som løsningen selv styrer efter: `PeakRiskPolicy.threshold_ratio = 0.9` i
  `app/domain/forecasting.py` (kan ændres med `PEAK_THRESHOLD_RATIO` i `app/config.py`). Ændres grænsen i koden,
  skal den ændres i DAX-målet *Spidslasttimer* samtidig.
- Forskellen på kode og BI er kun tidspunktet: koden bruger **prognosen** for de kommende timer (operationel
  beslutning), BI bruger den **faktisk leverede** effekt (taktisk og strategisk beslutning).
- Spidslast måles pr. ladested mod ladestedets egen nettilslutning. Det er **ikke** det samme som elnettets
  spidslastperiode kl. 17-21, hvor slutbrugerprisen har et tillæg (`tariff()` i `data/generate.py`). Den kalder
  vi *tarifspids*.
- Tarifspidsen kl. 17-21 er **dansk tid** (Europe/Copenhagen) og skal analyseres på kolonnen `hour_local` i
  `fact_site_hour`. Alt andet, også spidslasttimerne og afgrænsningen af måneder og kvartaler, er UTC. Kl. 17-21
  dansk tid er kl. 16-20 UTC om vinteren og kl. 15-19 UTC om sommeren, så `hour_start` kan ikke bruges direkte.

### Nedetid og oppetid

> **Nedetid** er den tid, en ladestander er i fejl: fra den melder fejl (`ChargePointFaulted`), til den melder
> klar igen (`ChargePointRecovered`). Nedetid tælles pr. ladestander, i minutter, døgnet rundt.
>
> **Oppetid** for et ladested i en periode = `1 − nedetid i minutter / (antal ladestandere × minutter i perioden)`.

- Nedetiden opstår i domænet: `Site.report_fault()` og `Site.report_recovered()` i `app/domain/model.py`.
  Feltet `downtime_minutes` følger med eventet `ChargePointRecovered` og findes i kilden
  `charge_point_faults.csv`.
- Et ladested med 10 ladestandere, hvor én er nede i et døgn, har altså mistet 1/10 døgn og ikke et helt døgn.
- En fejl tælles i den periode, hvor den **begynder**, også selvom den slutter i den næste (faktatabellen har én
  række pr. fejl).
- Der er ingen undtagelse for planlagt vedligehold, og hele døgnet tæller. Det er den strengeste læsning af
  kontrakten og den, kunden selv oplever.
- Nedetid på selve API'et (platformen) er **ikke** med. Den måles i driften (health check og Azure Monitor) og
  rapporteres for sig.

### Øvrige regler

- **Tider er UTC**, og måneder og kvartaler afgrænses i UTC, som i resten af løsningen. Eneste undtagelse er
  tarifspidsen (se ovenfor).
- Kornet i `fact_site_hour` er én time. Derfor er gennemsnitlig effekt i kW over timen og energi i kWh det samme
  tal, og `delivered_kw` kan summeres til kWh.

## 2. Datagrundlag

Tabelnavnene er gold-tabellerne fra issue #3, og kolonnenavnene er afstemt med ETL'en i `analytics/etl.py`.
Kolonnerne har kildernes navne fra `data/generate.py`. Derudover føjer ETL'en nøglen `date_key` til alle tre
faktatabeller, `grid_capacity_kw` til `fact_site_hour` og `sla_uptime_pct` til `dim_site`. To kolonner kommer
først på datawarehousets dag 2 (issue #3): `spot_price_dkk_kwh`, som KPI 6 bruger, og `hour_local` til
tarifspidsen.

| Gold-tabel | Korn (én række er) | Kolonner, KPI'erne bruger | Kilde |
|---|---|---|---|
| `fact_site_hour` | ét ladested × én time | `date_key`, `site_id`, `hour_start`, `hour_local`, `delivered_kw`, `grid_capacity_kw`, `lost_arrivals`, `spot_price_dkk_kwh` | `site_hourly_load.csv`, `sites.csv`, spotpriser (Energi Data Service) |
| `fact_session` | én ladesession | `date_key`, `site_id`, `energy_kwh`, `revenue_dkk` (målene bruger ikke `session_id`) | `sessions.csv` |
| `fact_fault` | én fejl på én ladestander | `date_key`, `charge_point_id`, `site_id`, `downtime_minutes` | `charge_point_faults.csv` |
| `dim_site` | ét ladested | `site_id`, `sla_uptime_pct`, kunde, segment, by | `sites.csv`, `contracts.csv`, `customers.csv` |
| `dim_charge_point` | én ladestander | `charge_point_id`, `site_id`, `vendor` | `charge_points.csv` |
| `dim_date` | én dato | `date_key`, `date`, `year`, `quarter`, `month` | genereres i ETL'en |

Forudsætninger, der skal passe med datawarehouset:

1. `spot_price_dkk_kwh` er spotprisen i **kr. pr. kWh** uden moms, afgifter og nettarif (Energi Data Service
   leverer kr. pr. MWh, så ETL'en dividerer med 1.000). København hører til prisområde DK2, de øvrige byer til DK1.
2. Alle tre faktatabeller knyttes til `dim_date` på `date_key`, et heltal på formen ÅÅÅÅMMDD (fx 20261130), som
   ETL'en danner: i `fact_site_hour` af datoen for `hour_start`, i `fact_session` af datoen for `plug_in_at` og i
   `fact_fault` af datoen for `faulted_at` (alle i UTC). Uden relationen til `fact_site_hour` virker målene i
   KPI 1, 2, 3, 4 og 6 ikke pr. måned eller kvartal.
3. `dim_date` har både `date_key` og `date`. Relationerne går på `date_key`, mens tidsfunktionerne i DAX
   (`SAMEPERIODLASTYEAR` i KPI 5) bruger `dim_date[date]`. Det virker, når `dim_date` er markeret som datotabel i
   Power BI på kolonnen `date`, og `date` har datatypen dato.
4. `dim_site` filtrerer alle tre faktatabeller, og `dim_charge_point` filtrerer `fact_fault` på `charge_point_id`
   (så oppetid kan vises pr. leverandør).

## 3. KPI'erne

SLA-målet i KPI 4 står i kontrakterne. De øvrige mål er gruppens forslag til styringsmål og er markeret med
*(forslag)*.

### KPI 1: Udnyttelse af nettilslutningen

| | |
|---|---|
| **Definition** | Den andel af nettilslutningens kapacitet, ladestedet faktisk har brugt i perioden |
| **Formel** | `Σ delivered_kw / Σ grid_capacity_kw` over periodens timer. Suppleres med *højeste udnyttelse*: den største `delivered_kw / grid_capacity_kw` i en enkelt time |
| **Kilde** | `fact_site_hour` |
| **Beslutning** | Taktisk: skal ladestedet have større nettilslutning, eller er der plads til flere ladestandere på den nuværende? Træffes af driftschefen sammen med den kundeansvarlige |
| **Mål** | Intet selvstændigt mål. Er højeste udnyttelse over 90 %, har ladestedet spidslasttimer, og dem er der mål for i KPI 2. Gennemsnittet følges over tid |

```dax
Leveret energi (kWh) = SUM ( fact_site_hour[delivered_kw] )

Kapacitet (kWh) = SUM ( fact_site_hour[grid_capacity_kw] )

Udnyttelse af nettilslutningen =
DIVIDE ( [Leveret energi (kWh)], [Kapacitet (kWh)] )

Højeste udnyttelse =
MAXX (
    fact_site_hour,
    DIVIDE ( fact_site_hour[delivered_kw], fact_site_hour[grid_capacity_kw] )
)
```

Gennemsnittet er lavt (8-15 %), fordi nætter og weekender tæller med. Det er den højeste udnyttelse og KPI 2, der
viser, om nettilslutningen er for lille.

### KPI 2: Spidslasttimer

| | |
|---|---|
| **Definition** | Antal timer i perioden, der er spidslasttimer efter den fælles definition |
| **Formel** | Antal rækker i `fact_site_hour`, hvor `delivered_kw > 0,9 × grid_capacity_kw` |
| **Kilde** | `fact_site_hour` |
| **Beslutning** | Taktisk: hvilke ladesteder skal først have udvidet nettilslutningen? Operationelt bruger driften samme grænse, når spidslastplanen begrænser effekten pr. bil. Træffes af driftschefen |
| **Mål** | Højst 20 spidslasttimer pr. ladested pr. kvartal *(forslag)* |

```dax
Spidslasttimer =
COUNTROWS (
    FILTER (
        fact_site_hour,
        fact_site_hour[delivered_kw] > 0.9 * fact_site_hour[grid_capacity_kw]
    )
) + 0

Andel spidslasttimer =
DIVIDE ( [Spidslasttimer], COUNTROWS ( fact_site_hour ) )
```

`+ 0` gør, at et ladested uden spidslasttimer viser 0 og ikke et tomt felt.

### KPI 3: Mistede ankomster

| | |
|---|---|
| **Definition** | Den andel af de biler, der ankom, som ikke kunne lade, fordi der ikke var en ledig ladestander |
| **Formel** | `Σ lost_arrivals / (Σ lost_arrivals + antal ladesessioner)` |
| **Kilde** | `fact_site_hour` (mistede ankomster) og `fact_session` (gennemførte ankomster) |
| **Beslutning** | Taktisk: skal ladestedet have **flere ladestandere**? Sammen med KPI 2 skelner den mellem de to investeringer: mange spidslasttimer peger på større nettilslutning, mange mistede ankomster peger på flere ladestandere. Træffes af den kundeansvarlige og kunden |
| **Mål** | Højst 5 % *(forslag)* |

```dax
Mistede ankomster = SUM ( fact_site_hour[lost_arrivals] )

Ladesessioner = COUNTROWS ( fact_session )

Andel mistede ankomster =
DIVIDE ( [Mistede ankomster], [Mistede ankomster] + [Ladesessioner] )
```

En mistet ankomst er også mistet omsætning. Tallet kommer i casens data fra simuleringen. I virkeligheden kan det
kun måles indirekte, fx fra appen eller en sensor ved indkørslen, og det skal fremgå af dashboardet.

### KPI 4: Oppetid pr. ladested mod SLA

| | |
|---|---|
| **Definition** | Oppetid efter den fælles definition, sammenlignet med kontraktens SLA |
| **Formel** | `1 − Σ downtime_minutes / (antal ladestandere × minutter i perioden)` |
| **Kilde** | `fact_fault`, `dim_charge_point`, `fact_site_hour` (periodens timer) og `dim_site` (SLA fra `contracts.csv`) |
| **Beslutning** | Taktisk: overholder vi kontrakten, og hvilke ladesteder og leverandører af ladestandere skal der sættes ind over for? Træffes af den kundeansvarlige (dialog med kunden) og driftschefen (service og udskiftning) |
| **Mål** | Kontraktens SLA, opgjort **pr. kvartal**: 99,0 % for offentlige ladesteder og flåder, 97,5 % for boligforeninger, ejendomme og parkering (`sla_uptime_pct`) |

```dax
Nedetid (min) = SUM ( fact_fault[downtime_minutes] )

-- Det antal minutter, ladestanderne tilsammen kunne have været i drift.
-- Regnes pr. ladested: antal ladestandere × antal timer med data × 60.
Ladestander-minutter =
SUMX (
    VALUES ( dim_site[site_id] ),
    VAR Ladested = dim_site[site_id]
    VAR Ladestandere =
        COUNTROWS ( FILTER ( dim_charge_point, dim_charge_point[site_id] = Ladested ) )
    VAR Timer = CALCULATE ( COUNTROWS ( fact_site_hour ) )
    RETURN Ladestandere * Timer * 60
)

-- Tomt felt i perioder uden data (ellers ville de vise 100 % oppetid)
Oppetid =
VAR Mulige = [Ladestander-minutter]
RETURN
    IF ( Mulige > 0, 1 - DIVIDE ( [Nedetid (min)], Mulige ) )

SLA-mål = MIN ( dim_site[sla_uptime_pct] ) / 100

-- Antal ladesteder, der ligger under deres eget SLA-mål i den valgte periode
Ladesteder under SLA =
COUNTROWS (
    FILTER (
        VALUES ( dim_site[site_id] ),
        -- Ladesteder uden data i perioden tælles ikke med (et tomt felt regnes ellers som 0)
        NOT ISBLANK ( [Oppetid] ) && [Oppetid] < [SLA-mål]
    )
) + 0
```

*SLA-mål* giver kun mening for ét ladested ad gangen, fordi kontrakterne har forskellige mål. På tværs af
ladesteder bruges *Ladesteder under SLA*. Målene vises pr. kvartal. `contracts.csv` har kun selve procenten, så
kvartalet er vores forudsætning om, hvordan kontrakten opgør SLA'en.

### KPI 5: Leveret energi og omsætning pr. måned

| | |
|---|---|
| **Definition** | Den energi, der er leveret til bilerne, og omsætningen fra salget af den, pr. måned |
| **Formel** | `Σ energy_kwh` og `Σ revenue_dkk` for ladesessioner tilsluttet i måneden. Vækst = ændring i forhold til samme måned året før |
| **Kilde** | `fact_session` |
| **Beslutning** | Strategisk: hvordan udvikler efterspørgslen sig, og hvor skal der investeres i kapacitet og nye ladesteder? Træffes af ledelsen |
| **Mål** | Vækst i leveret energi på mindst 15 % år til år *(forslag)* |

```dax
Leveret energi, sessioner (kWh) = SUM ( fact_session[energy_kwh] )

Omsætning (kr.) = SUM ( fact_session[revenue_dkk] )

Omsætning pr. kWh =
DIVIDE ( [Omsætning (kr.)], [Leveret energi, sessioner (kWh)] )

Vækst i leveret energi =
VAR Nu = [Leveret energi, sessioner (kWh)]
VAR SidsteAar =
    CALCULATE (
        [Leveret energi, sessioner (kWh)],
        SAMEPERIODLASTYEAR ( dim_date[date] )
    )
RETURN
    -- Tomt felt i måneder uden data (ellers ville de vise -100 %)
    IF ( NOT ISBLANK ( Nu ), DIVIDE ( Nu - SidsteAar, SidsteAar ) )
```

Væksten vises pr. måned. 2026 har kun data til og med november, så året 2026 kan ikke sammenlignes direkte med
hele 2025. I data ligger væksten mellem 10 % og 24 % pr. måned (lavest i oktober med 9,8 %, højest i januar med 23,7 %).

Energi og omsætning tages fra ladesessionerne, fordi ladesessionen er afregningsgrundlaget. Omsætningen er salg af energi.
Det faste abonnement i kontrakten (`monthly_fee_dkk`) er ikke med.

### KPI 6: Energiomkostning ved spotpris

| | |
|---|---|
| **Definition** | Hvad den leverede energi har kostet at købe til spotpris, og hvor meget dyrere energien er i spidslasttimerne |
| **Formel** | Omkostning = `Σ (delivered_kw × spot_price_dkk_kwh)` pr. time. Vægtet indkøbspris = omkostning / leveret energi. Sammenlignes med den simple gennemsnitlige spotpris i perioden |
| **Kilde** | `fact_site_hour` (spotprisen er den eksterne datakilde fra Energi Data Service) |
| **Beslutning** | Strategisk: hvad koster spidslast os, og kan det betale sig at flytte mere ladning til billige timer eller ændre prisstrukturen? Træffes af ledelsen |
| **Mål** | Vægtet indkøbspris må ikke ligge over den gennemsnitlige spotpris *(forslag)*. Ligger den over, lader bilerne mest i de dyre timer |

```dax
Energiomkostning, spot (kr.) =
SUMX (
    fact_site_hour,
    fact_site_hour[delivered_kw] * fact_site_hour[spot_price_dkk_kwh]
)

Vægtet indkøbspris (kr./kWh) =
DIVIDE ( [Energiomkostning, spot (kr.)], [Leveret energi (kWh)] )

Gennemsnitlig spotpris (kr./kWh) = AVERAGE ( fact_site_hour[spot_price_dkk_kwh] )

-- Samme betingelse som i målet Spidslasttimer (den fælles definition)
Spotpris i spidslasttimer (kr./kWh) =
AVERAGEX (
    FILTER (
        fact_site_hour,
        fact_site_hour[delivered_kw] > 0.9 * fact_site_hour[grid_capacity_kw]
    ),
    fact_site_hour[spot_price_dkk_kwh]
)
```

Spotprisen er kun en del af den reelle indkøbspris (nettarif, afgifter og moms kommer oveni). KPI'en viser derfor
forskellen mellem dyre og billige timer og ikke VoltEdges dækningsbidrag.

## 4. Kontrolværdier

Tallene er regnet direkte på rådata i `data/synthetic/` (hele perioden januar 2025 – november 2026, 16.776 timer
pr. ladested) med formlerne ovenfor. De bruges til at afstemme dashboardet: viser Power BI noget andet, er der en
fejl i et mål, en relation eller i ETL'en. Rækker, der havner i karantæne i ETL'en, kan give små afvigelser.
Tallene er regnet på data fra generatoren efter rettelsen af afbrudte ladesessioner (issue #15).

| Ladested | Kapacitet (kW) | Ladestandere | Udnyttelse | Spidslasttimer | Mistede ankomster | Andel mistede | Oppetid | SLA |
|---|---|---|---|---|---|---|---|---|
| VE-AAR-01 | 120 | 8 | 12,0 % | 0 | 578 | 3,5 % | 99,34 % | 99,0 % |
| VE-CPH-01 | 80 | 12 | 12,4 % | 137 | 1.358 | 14,7 % | 99,10 % | 97,5 % |
| VE-ODE-01 | 200 | 16 | 7,8 % | 4 | 3.803 | 24,5 % | 99,08 % | 97,5 % |
| VE-KOL-01 | 160 | 10 | 8,8 % | 54 | 1.774 | 25,1 % | 98,97 % | 99,0 % |
| VE-AAL-01 | 90 | 6 | 12,0 % | 2 | 673 | 5,4 % | 99,16 % | 99,0 % |
| VE-CPH-02 | 110 | 20 | 15,3 % | 266 | 1.977 | 12,8 % | 99,05 % | 97,5 % |

Der er i alt 463 spidslasttimer. Samlet leveret energi er 1.367.665 kWh i `sessions.csv` og 1.368.829 kWh i
`site_hourly_load.csv`. Forskellen
(0,09 %) er de ladesessioner, der stadig var i gang, da perioden sluttede. KPI 6 kan først afstemmes, når spotpriserne
er indlæst.

Eksempel på, hvordan tallene læses: VE-CPH-02 har flest spidslasttimer og peger på **større nettilslutning**.
VE-ODE-01 har næsten ingen spidslasttimer, men mister hver fjerde ankomst, og peger på **flere ladestandere**.
VE-KOL-01 ligger under sit SLA-mål på 99,0 % set over hele perioden.

Oppetiden i tabellen er for hele perioden og er kun til afstemning. Målt pr. kvartal, som SLA'en vurderes, ligger
VE-KOL-01 under målet i 5 af 8 kvartaler, VE-AAL-01 i 4 og VE-AAR-01 i 1. De tre ladesteder med et mål på 97,5 %
overholder det i alle kvartaler.

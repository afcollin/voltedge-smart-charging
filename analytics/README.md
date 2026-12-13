# Datawarehouse og ETL

ETL-jobbet i `analytics/etl.py` bygger CSV-filer til Power BI i tre lag. Kør `python -m analytics.etl` fra projektroden. Resultatet ligger i `analytics/warehouse/`, som er genereret og ignoreret af Git.

## Datakilder og lineage

| Kilde | Bronze | Silver | Gold |
|---|---|---|---|
| `data/synthetic/customers.csv` | rå kopi | `customers.csv` | `dim_site` |
| `data/synthetic/contracts.csv` | rå kopi | `contracts.csv` | SLA i `dim_site` |
| `data/synthetic/sites.csv` | rå kopi | `sites.csv` | `dim_site` |
| `data/synthetic/charge_points.csv` | rå kopi | `charge_points.csv` | `dim_charge_point` |
| `data/synthetic/sessions.csv` | rå kopi | `sessions.csv` | `fact_session` |
| `data/synthetic/site_hourly_load.csv` | rå kopi | `site_hourly_load.csv` | `fact_site_hour` |
| `data/synthetic/charge_point_faults.csv` | rå kopi | `charge_point_faults.csv` | `fact_fault` |
| `data/external/weather_hourly.csv` | rå kopi | `weather_hourly.csv` | temperatur i `fact_site_hour` |
| Energi Data Service | `spotprices_dk.csv` | `spotprices_dk.csv` | pris i `fact_site_hour` |

Spotpriserne hentes fra [Energi Data Service (Energinet)](https://www.energidataservice.dk/). `Elspotprices` leverer historiske timepriser frem til 30. september 2025. Det nyere [DayAheadPrices-datasæt](https://www.energidataservice.dk/tso-electricity/DayAheadPrices) leverer kvarterspriser fra 1. oktober 2025; de samles til en timepris som gennemsnittet af kvartererne. Begge datasæt bruger DKK pr. MWh. Perioden er 2025-01-01 til og med 2026-11-30 for prisområderne DK1 og DK2. Datasættet udgives under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

API'ets `start` og `end` fortolkes i dansk lokaltid. Hentegrænsen er derfor sat, så de UTC-timer, der hører til perioden, dækkes præcist; tidsstemplerne i cachefilen og resten af warehouse er stadig UTC.

Resultatet caches i `data/external/spotprices_dk.csv` med kolonnerne `hour_start` (UTC), `price_area` og `spot_price_dkk_mwh`. En gyldig cache bruges først, så ETL'en kan køre uden netadgang og uden unødige API-kald. Hvis cachen mangler, forsøger ETL'en at hente priserne fra API'et og gemmer dem lokalt. Ladesteder i Aarhus, Aalborg, Kolding og Odense knyttes til DK1, og København knyttes til DK2. Spotprisen er engrosprisen og indeholder ikke tariffer, afgifter eller moms.

## Grain og relationer

| Gold-tabel | Grain | Centrale felter |
|---|---|---|
| `dim_date` | Én kalenderdato | `date_key` |
| `dim_site` | Ét ladested | kunde, segment, by, kapacitet og SLA |
| `dim_charge_point` | Én ladestander | ladested og leverandør |
| `fact_session` | Én ladesession | energi, effekt, indtægt og startdato |
| `fact_site_hour` | Ét ladested pr. UTC-time | leveret og ønsket effekt, kapacitet, temperatur, spotpris og mistede ankomster |
| `fact_fault` | Én fejl | ladestander, tidspunkt og nedetid |

`hour_start` er tidsnøglen i UTC. `hour_local` er samme time i `Europe/Copenhagen` med UTC-offset, så Power BI kan vise dansk klokketid korrekt ved skift mellem sommer- og vintertid. `fact_site_hour.spot_price_dkk_kwh` er i DKK/kWh; Energinets DKK/MWh divideres med 1.000. København knyttes til prisområde DK2.

```mermaid
erDiagram
    DIM_DATE ||--o{ FACT_SESSION : date_key
    DIM_DATE ||--o{ FACT_SITE_HOUR : date_key
    DIM_DATE ||--o{ FACT_FAULT : date_key
    DIM_SITE ||--o{ FACT_SESSION : site_id
    DIM_SITE ||--o{ FACT_SITE_HOUR : site_id
    DIM_SITE ||--o{ FACT_FAULT : site_id
    DIM_SITE ||--o{ DIM_CHARGE_POINT : site_id
    DIM_CHARGE_POINT ||--o{ FACT_SESSION : charge_point_id
    DIM_CHARGE_POINT ||--o{ FACT_FAULT : charge_point_id
```

## Datakvalitet og afstemning

Rækker med fejl får en forklaring i en `quarantine_*.csv`-fil i silver. Reglerne kontrollerer blandt andet nøglernes unikhed, obligatoriske værdier, tal og ikke-negative energimængder, tidsstempler med tidszone, relationer mellem kunde/ladested/ladestander, temperatur- og spotprisdækning samt gyldige intervaller for sessioner og fejl. Unikhed for `fact_site_hour` vurderes efter normalisering til UTC, så to tidsstempler for samme time ikke kan blive to rækker.

Før generatorrettelsen i #16 fandt kvalitetsreglerne 78 syntetiske sessioner, hvor sluttidspunktet lå før starttidspunktet. Generatoren blev rettet, så nye data ikke længere indeholder disse ugyldige sessioner.

Før gold-filerne udskiftes, afstemmes hver faktatabel: antal rækker ind = antal rækker i gold + antal rækker i karantæne. Hvis afstemningen fejler, røres de eksisterende gold-filer ikke. Gold skrives samlet og udskiftes som ét sæt. Sortering og UTC-normalisering gør gentagne kørsler med samme kilder idempotente.

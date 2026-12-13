# Power BI-dashboard

Dashboardet er den uafhængige BI-løsning (issue #9). Det læser gold-tabellerne fra datawarehouset
(`analytics/warehouse/gold/`, se [analytics/README.md](../README.md)) og bruger KPI-definitionerne fra
[docs/kpi.md](../../docs/kpi.md). Det taler ikke med API'et og kører derfor videre, selv om den operationelle løsning
er nede.

![Ledelsesoverblik](../../docs/figurer/powerbi-ledelsesoverblik.png)

![Kapacitet og spidslast](../../docs/figurer/powerbi-kapacitet-og-spidslast.png)

Begge sider findes også som PDF i [docs/figurer/powerbi-dashboard.pdf](../../docs/figurer/powerbi-dashboard.pdf), så
dashboardet kan ses uden Power BI Desktop.

## Hvem bruger det, og til hvilke beslutninger?

| Side | Bruger | Beslutning | Visualiseringer |
|---|---|---|---|
| **Ledelsesoverblik** | Ledelsen og de kundeansvarlige | *Strategisk:* Hvordan udvikler efterspørgslen sig? *Taktisk:* Overholder vi SLA'en over for kunden? | Seks KPI-kort, leveret energi pr. måned med vækst i forhold til året før, tabel pr. ladested med udnyttelse, spidslast, mistede ankomster, oppetid og SLA-mål. Filtre for år og kvartal, fordi SLA'en opgøres pr. kvartal (KPI 4) |
| **Kapacitet og spidslast** | Driftschefen og de kundeansvarlige | *Taktisk:* Hvilke ladesteder har brug for større nettilslutning eller flere ladestandere? *Strategisk:* Hvad koster spidslast? | Heatmap over udnyttelse pr. ugedag og klokkeslæt (dansk tid), punktdiagram med spidslasttimer mod mistede ankomster, udnyttelse mod temperatur kl. 17-21 og spotpris i spidslasttimer |

Punktdiagrammet er sidens vigtigste: et ladested højt oppe har mange spidslasttimer og peger på **større
nettilslutning**, et ladested langt til højre mister mange ankomster og peger på **flere ladestandere** (KPI 2 og 3 i
`docs/kpi.md`).

## Projektet

Dashboardet er gemt som Power BI Project (`.pbip`), så både datamodel og rapport er tekstfiler, der kan
versionsstyres og reviewes:

| Mappe | Indhold |
|---|---|
| `VoltEdge.SemanticModel/definition/` | Datamodellen i TMDL: de seks gold-tabeller med Power Query, relationerne i `relationships.tmdl` og de 20 DAX-mål fra `docs/kpi.md` (mapperne *KPI 1* til *KPI 6*) |
| `VoltEdge.SemanticModel/definition/expressions.tmdl` | Parameteren `WarehouseFolder`: mappen med gold-CSV-filerne |
| `VoltEdge.Report/definition/pages/` | De to sider og deres visualiseringer i PBIR-format (JSON) |

**Datamodellen** er et stjerneskema. `dim_site` filtrerer de tre faktatabeller, `dim_date` filtrerer dem via
`date_key` og er markeret som datotabel, og `dim_charge_point` filtrerer `fact_fault`, så oppetid kan vises pr.
leverandør. Power BI's automatiske datotabeller er slået fra, fordi `dim_date` findes. Tre hjælpekolonner laves i
Power Query: `maaned` og `kvartal` i `dim_date`, og `time_lokal`, `ugedag` og `temperatur_interval` i
`fact_site_hour` (fra kolonnen `hour_local`, så heatmappet viser dansk tid).

## Sådan opdateres data

1. Byg datawarehouset fra projektroden:
   ```
   python data/generate.py        # hvis data/synthetic/ mangler
   python -m analytics.etl
   ```
2. Åbn `analytics/powerbi/VoltEdge.pbip` i Power BI Desktop (Windows).
3. Ligger repoet et andet sted end på Andreas' PC, så ret parameteren: **Hjem → Transformér data → Rediger
   parametre → WarehouseFolder** til den fulde sti til `analytics\warehouse\gold`.
4. Tryk **Opdater**.

I drift ville ETL-jobbet køre dagligt, og datasættet blive opdateret efter en tidsplan i Power BI-tjenesten. Det er
ikke sat op i projektet, fordi data er syntetiske.

## Kontrol af tallene

Tallene er afstemt med kontrolværdierne i `docs/kpi.md` afsnit 4. For hele perioden er der 463 spidslasttimer (2025:
149, 2026: 314), og spotprisen er i gennemsnit 0,76 kr./kWh, vægtet efter forbrug 0,84 kr./kWh og i spidslasttimerne
1,20 kr./kWh. For 2026 er den leverede energi 704.373 kWh, 17,4 % mere end januar-november 2025.

Pr. kvartal er der højst to ladesteder under SLA, fx to i 2026 K1 (Aalborg Havnefront og Fjordlog depot Kolding)
og ingen i 2026 K4. Står kvartalsmenuen på "Alle", viser kortet SLA'en for hele året: 1 ladested under SLA i 2026
(Fjordlog depot Kolding), selv om Aalborg Havnefront lå under SLA i både K1 og K2. Vælg derfor et kvartal for at se
SLA'en, som kontrakten opgør den. 2026 K4 dækker kun oktober og november, fordi data slutter 30. november.
Temperaturdiagrammet medtager timerne, der starter kl. 17, 18, 19 og 20 dansk tid
(`time_lokal` < 21), altså tarifspidsen kl. 17-21. Under 0 °C er udnyttelsen 25,8 % mod 21,9 % ved 10-15 °C.

## AI-brug

Datamodellen (TMDL) og siderne (PBIR) er skrevet med Claude Code ud fra issue #9 og `docs/kpi.md`. Rapportens filer
er valideret mod Microsofts JSON-skemaer, åbnet og gemt i Power BI Desktop, og tallene er kontrolleret mod
kontrolværdierne ovenfor.

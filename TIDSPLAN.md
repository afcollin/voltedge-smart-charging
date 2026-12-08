# Tidsplan – VoltEdge Smart Charging

Mål: **alt færdigt søndag 13. december 2026.** Mandag 14. december er buffer. Aflevering i WISEflow fredag
18. december.

## Sådan arbejder du

Åbn repo-mappen i VS Code, start Claude Code, og skriv:

> **Jeg er [dit navn] – hvilke opgaver skal jeg lave?**

Agenten fortæller, hvad du skal lave i dag, og spørger, om den må gå i gang. Svar **"ja, gå i gang"**.
Agenten laver opgaven, forklarer den for dig og stiller et par kontrolspørgsmål. Til sidst spørger den, om den må
aflevere arbejdet (commit og pull request). Du behøver ikke kunne git: agenten klarer det. Det er **dig**, der
står som forfatter, så læs forklaringen. Til eksamen bliver du spurgt om din del.

## Dag for dag

| Dag | Jonas | Simon | Jonathan | Oscar | Andreas |
|---|---|---|---|---|---|
| **Tir 8.** | Acceptér invitationen, sæt op, se PR #1 igennem | Acceptér, sæt op, **godkend PR #1 og PR #8** | Starter senere: sætter op, når han er klar | Acceptér, sæt op, se PR #1 igennem | Merge #1 og #8, udrul til Azure, rapport |
| **Ons 9.** | **#2 dag 1:** træn og evaluér ML-modellen | **#3 dag 1:** datawarehouse (interne kilder) | **#4:** KPI-definitioner og DAX | **#5:** Postman-collection og Newman | Rapport afsnit 1-3 |
| Ons aften | Review Simons og Jonathans PR | Review Jonas' PR | Review Oscars PR | – | Review Jonas og Simon |
| **Tor 10.** | **#2 dag 2:** gem modellen, modelkort, test | **#3 dag 2:** spotpriser (ekstern kilde) | **#10:** governance, privacy og AI-forordningen | **#6:** drift, incident management, runbooks | **#9:** Power BI (når Simons dag 1 er merget), rapport afsnit 4-5 |
| Tor aften | Review Simons og Jonathans PR | Review Jonas' PR | Review Oscars PR | Review Andreas' Power BI-PR | Review og merge |
| **Fre 11.** | Ret efter review | Ret efter review | Ret efter review | Ret efter review | Rapport afsnit 6 |
| Fre aften | **Alt er merget** | | | | |
| **Lør 12.** | Læs rapportudkastet | Læs rapportudkastet | Læs rapportudkastet | Læs rapportudkastet | Afsnit 7, AI-deklaration, videomanuskript |
| **Søn 13.** | **Videooptagelse** (egne stemmer) og korrektur | samme | samme | samme | samme |

**Hvem reviewer hvem:** Jonas reviewer Simon og Jonathan. Simon reviewer Jonas. Jonathan reviewer Oscar.
Simon reviewer Andreas' Azure-PR (#8), og Oscar reviewer Andreas' Power BI-PR (#9). Andreas reviewer også Jonas og Simon.

## Hvem gør hvad

| Person | Issue | Opgave | Rapportafsnit |
|---|---|---|---|
| Jonas | #2 | ML-belastningsmodel som domain service (2 dage) | 6 og 4 |
| Simon | #3 | Datawarehouse og ETL med eksterne datakilder (2 dage) | 6 |
| Jonathan | #4 og #10 | KPI-definitioner og DAX, governance, privacy og AI-forordningen | 6 |
| Oscar | #5 og #6 | Postman-collection og overdragelse til drift | 5 |
| Andreas | #7 og #9 | Fundament, Azure, Power BI-dashboard, rapport og samling | alle |

## Til videoen søndag (5-10 minutter, egne stemmer)

Hver person fremlægger sin egen del (ca. 1-2 minutter). Andreas laver manuskriptet lørdag.

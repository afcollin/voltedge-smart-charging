# Governance, privacy og compliance

Dokumentet beskriver, hvem der ejer data i Load Management-løsningen, hvordan datakvaliteten sikres, og hvad
GDPR, AI-forordningen og NIS2 betyder for VoltEdge. Det hører til rapportens afsnit 6 (datakvalitet, governance,
sikkerhed, privacy og compliance) og afsnit 4 (sikkerhed som kvalitetsattribut).

Løsningen er en MVP på syntetiske data. Hvert afsnit skelner derfor mellem det, der **findes** i koden i dag
(med henvisning til filen), og det, der **mangler**, før løsningen kan sættes i drift hos en rigtig kunde. De
juridiske klassifikationer er gruppens egen vurdering pr. 10. december 2026 og ikke juridisk rådgivning.

## 1. Dataejerskab

Tre roller (forløb 5, dag 1):

- **Data owner:** den i forretningen, der har ansvaret for data og beslutter, hvem der må bruge dem til hvad.
- **Data steward:** den, der i hverdagen sørger for, at definitioner og kvalitet holder.
- **Data custodian:** den, der teknisk opbevarer og beskytter data.

Casen navngiver ikke rollerne, så fordelingen er gruppens forslag. Ejerskabet følger bounded contexts: den
context, der skaber data, ejer dem.

| Data | Hvor i løsningen | Data owner | Data steward | Data custodian |
|---|---|---|---|---|
| Ladested og ladestandere | `sites`, `charge_points` (`app/persistence.py`) | Driftschefen | Driftskoordinator (opretter og retter stamdata) | Platformteamet (PostgreSQL i Azure, `infra/main.bicep`) |
| Ladesession (effekttildeling) | `charging_sessions`, `domain_events` | Produktejeren for Load Management | Driftskoordinator | Platformteamet |
| Målinger | `site_hourly_load` (timegennemsnit af målt effekt pr. ladested) | Driftschefen | Dataanalytiker i BI-teamet | Platformteamet |
| Prognoser og spidslastplaner | `load_forecasts` og modelfilen `models/load_forecast.joblib` (version `lf-2026-12-10`) | Produktejeren for Load Management, som også godkender en ny modelversion | Den modelansvarlige (træning, evaluering i `ml/evaluering.md` og modelkortet `docs/modelkort.md`) | Platformteamet |
| Kunder og kontrakter | CRM, en anden bounded context (`customers.csv`, `contracts.csv`) | Salgschefen | Kundeansvarlige | CRM-systemets driftsansvarlige |
| Datawarehouse og KPI'er | Gold-tabellerne fra `analytics/etl.py`, definitionerne i `docs/kpi.md` (issue #4) | BI-ansvarlig | Dataanalytiker i BI-teamet (definitioner og kvalitetsregler) | BI-teamet |

To konsekvenser af fordelingen:

- **Load Management ejer ikke kundedata.** Ladestedet har kun en reference til kunden (`customer_id` i `Site`,
  `app/domain/model.py`). Navn og kontrakt bliver i CRM.
- **"Ladesession" har en ejer i hver bounded context, fordi ordet betyder to ting.** I Load Management er
  ladesessionen effekttildeling, og tabellen viser den ejer. I Billing er den afregningsgrundlag og ejes af
  den ansvarlige for Billing, som ligger uden for MVP'en. De fælles KPI-definitioner ligger hos BI-ansvarlig.

## 2. Datakvalitet

Datakvaliteten kontrolleres tre steder: i API-kontrakten (`app/schemas.py`), i domænets invarianter
(`app/domain/model.py`) og i ETL'ens kvalitetsregler (`analytics/etl.py`). ETL'en sender rækker, der bryder en
regel, i karantæne med en årsag (`quarantine_<tabel>.csv`) i stedet for at slette dem eller lade dem gå videre.

| # | Dimension | Risiko og eksempel fra løsningen | Kontrol i koden | Kontrol i ETL'en |
|---|---|---|---|---|
| 1 | Validitet | En værdi er umulig. **Rigtigt eksempel:** 78 af 65.790 ladesessioner sluttede, før de startede (se nedenfor) | `app/schemas.py` afviser værdier uden for faste intervaller med 422 (`requested_kw` 1,4-400, `energy_kwh` 0-500, `power_kw` 0-1000) og id'er, der ikke følger mønstret. Value objects `Power` og `Energy` afviser negative og uendelige tal. Rækkefølgen af start- og sluttid tjekkes ikke | Reglen "plug_out_at skal være efter plug_in_at", talintervaller (`_check_numeric`) og datoformat |
| 2 | Unikhed | Ladestanderen sender samme start-besked to gange efter et timeout, så ladesessionen tælles dobbelt | `Site.start_session()` er idempotent på `session_id`. `session_id` er primærnøgle, og et unikt indeks tillader højst én aktiv ladesession pr. ladestander (`app/persistence.py`) | `_check_unique` på nøglerne, fx `session_id` og (`site_id`, `hour_start`) |
| 3 | Fuldstændighed | Der mangler målinger for nogle timer, eller vejr-API'et svarer ikke, så prognosen mangler input | Manglende historik giver tomme lag-features, og en manglende eller fejlende model giver fallback (`app/domain/forecasting.py`). Manglende vejr giver normaltemperaturer (`app/weather.py`). `samples` i `site_hourly_load` tæller målingerne bag hver time | `_check_required` på obligatoriske felter, "mangler temperatur for by og UTC-time" og afstemningen: rækker ind = rækker ud + karantæne. Manglende timer opdages ikke |
| 4 | Aktualitet | Uret i en ladestander går forkert, så en måling lander i en forkert time | `_timestamp()` i `app/service.py` afviser tidsstempler mere end 5 minutter ude i fremtiden. Udelades tidsstemplet, bruges serverens tid | Ingen regel |
| 5 | Nøjagtighed | En ladestander trækker mere, end den har fået tildelt (casen A4.1) | `Site.register_meter_value()` lægger ladestedets målte effekter sammen og registrerer eventet `GridCapacityExceeded`, når summen overstiger nettilslutningens kapacitet. Eventet varsles til driften (`app/notifier.py`). Målingen sammenlignes ikke med den enkelte ladesessions effekttildeling, så afvigelsen opdages først, når hele ladestedet overskrider kapaciteten, og den forhindres ikke | Ingen regel |
| 6 | Konsistens | Tider i forskellige tidszoner, eller en ladesession, der peger på en ladestander på et andet ladested | `_timestamp()` kræver tidszone. `Site` afviser en ladestander, der ikke hører til ladestedet (404). Fremmednøgler sikrer, at ladestedet og ladestanderen findes. Summen af tildelt effekt holdes under kapaciteten, også ved samtidige kald (optimistisk låsning med `version` på `sites`) | Tidspunkter uden tidszone afvises, resten omregnes til UTC. Referentiel integritet til kunde, ladested og ladestander, og reglen "ladestanderen tilhører et andet site" |

### Eksemplet: 78 ladesessioner, der sluttede, før de startede

1. **Fundet:** Første kørsel af ETL'en (PR #17) gav 65.790 ladesessioner ind = 65.712 i gold + 78 i karantæne.
   Alle 78 havde årsagen "plug_out_at skal være efter plug_in_at" og 0 kWh.
2. **Årsag (issue #15):** Fejlen lå i kilden, `data/generate.py`. En fejl på en ladestander afbrød også biler,
   der ankom, efter at fejlen var rettet, og de fik en sluttid før deres starttid.
3. **Rettet ved kilden (PR #16):** Reglen `interrupted_by_fault()` sammenligner nu med bilens ankomst, og
   `tests/test_generate.py` tester, at ingen ladesession slutter, før den starter.
4. **Kontrolleret:** På de nye data giver ETL'en 65.790 ind = 65.790 i gold + 0 i karantæne.

Eksemplet viser, hvorfor karantæne er bedre end at slette: fejlen blev synlig, fik en ejer og blev rettet i
kilden, og kontrolværdierne i `docs/kpi.md` blev regnet om bagefter: spidslasttimerne steg fra 458 til 463 (PR #16).

### Det, der mangler

- Der er ingen regel for **aktualitet** eller **nøjagtighed** i ETL'en. Den tjekker fx ikke, hvor gamle de
  nyeste data er, eller om `energy_kwh` er mulig med ladestanderens effekt og ladesessionens varighed.
- **Fuldstændighed** er kun delvist dækket. ETL'en ser på de rækker, der findes, og opdager ikke, at et ladested
  mangler hele timer. Ingen alarm opdager, at et ladested holder op med at sende målinger.
- Afstemningen kan ikke fejle i dag, fordi ETL'en kun ændrer kolonner og ikke antallet af rækker. Den får først
  værdi, når ETL'en også filtrerer eller samler rækker (datawarehousets dag 2, issue #3).
- Fejlen fra eksemplet kan også komme ind gennem API'et. `Site.end_session()` tjekker ikke, at sluttiden ligger
  efter starttiden, og API'et afviser ikke tidsstempler langt **tilbage** i tiden. ETL-reglen fanger det kun i
  CSV-kilderne, for ETL'en læser ikke API'ets database.

## 3. GDPR

### Hvilke data kan være personoplysninger?

Issue #10 nævner kontrakt- og bruger-id i ladesessioner som mulige personoplysninger. Dem har løsningen ikke: en
ladesession indeholder hverken bruger-id, ladebrik, nummerplade eller kontrakt-id, og kunderne er organisationer
(kommuner, boligforeninger og virksomheder), ikke privatpersoner. Det er et bevidst valg (dataminimering), for effekttildeling kræver kun at vide, hvilken ladestander
der beder om hvor meget effekt. Nogle data kan alligevel henføres til en person, når de kombineres med andre
oplysninger (GDPR artikel 4, nr. 1):

| Data | Hvor | Kan det henføres til en person? |
|---|---|---|
| `session_id`, `charge_point_id`, start- og sluttid, energi | `charging_sessions`, `domain_events`, `fact_session` i datawarehouset | Ja, indirekte. Den, der afregner ladesessionen (Billing, uden for MVP'en), kender betaleren. I en boligforening eller en bilflåde kan en fast ladestander og et fast mønster pege på én beboer eller én chauffør |
| `payment_type` og `revenue_dkk` | `sessions.csv` og `fact_session` | Kun en kategori (fx app eller beboerabonnement) og et beløb, ingen betaler. Gør en ladesession lettere at genkende |
| Ladestedets placering | `sites` (`latitude`, `longitude`) | Ikke i sig selv. Sammen med en ladesession viser den, hvor en bestemt bil var hvornår |
| Klientens IP-adresse samt `session_id` og `charge_point_id` i stien | Loggen (`audit_log` i `app/main.py`, `app/security.py`) | API'et kaldes af OCPP-gatewayen og driften, ikke af elbilister. IP-adressen kan være en personoplysning, hvis en medarbejder kalder API'et fra egen maskine. Id'erne er de samme som i første række og slettes med loggen efter 30 dage |
| Timebelastning pr. ladested | `site_hourly_load`, `fact_site_hour` | Nej, når flere biler lader. På et lille ladested med én bil ad gangen kan timetal afsløre én persons vaner |

Ladesessioner skal derfor behandles som **pseudonymiserede personoplysninger**. MVP'en har ingen nøgle til
personen, men det har den, der afregner ladesessionen. Så længe VoltEdge eller kunden med rimelige midler kan
finde frem til personen, er data omfattet af GDPR (artikel 4, nr. 5, og forløb 5, dag 5: "pseudonymiseret data
er stadig persondata").

### Principperne og hvordan løsningen håndterer dem

| Princip | Sådan håndteres det | Status |
|---|---|---|
| Formålsbegrænsning | Ladesessioner bruges til effekttildeling, prognoser og drift af ladestedet. De må ikke bruges til at kortlægge enkeltpersoners adfærd, fx en chaufførs arbejdstider | Mangler: formålet skal skrives ind i kontrakten med kunden |
| Dataminimering | API-kontrakten har ingen felter til personer (`app/schemas.py`). Målehistorikken gemmes kun som timegennemsnit pr. ladested (`record_load_sample()` i `app/persistence.py`). Pr. ladesession gemmes kun den seneste måling, ikke en tidsserie. Prognosen bruger kun timetal pr. ladested. Loggen indeholder aldrig API-nøgler eller kaldets body | Findes |
| Rigtighed | Kvalitetsreglerne i afsnit 2 | Findes delvist |
| Opbevaringsbegrænsning | Forslag: ladesessioner og events på enkeltniveau i 13 måneder, så en fejl eller en kundehenvendelse kan undersøges, også når den først opdages i sammenligningen med samme måned året før. Derefter kun timetal pr. ladested. Fristen gælder også kopien i datawarehouset (`fact_session`). Modellen trænes på timetal og har ikke brug for ladesessioner. Logs gemmes i 30 dage (`infra/main.bicep`) | Mangler: der er intet slettejob, hverken i databasen eller i datawarehouset, og afsluttede ladesessioner bliver liggende |
| Privacy by design (artikel 25) | Personen holdes ude af Load Management: koblingen mellem ladesession og betaler hører til i Billing. Adgang kræver en af to nøgler (afsnit 5) | Findes delvist: datawarehouset får `session_id` i klartekst. ETL'en bør erstatte det med en hashet nøgle |
| Dataansvarlig og databehandler (artikel 4, nr. 7 og 8, og artikel 28) | Vores vurdering: for kundens egne brugere (fx boligforeningens beboere) er kunden dataansvarlig og VoltEdge databehandler for driften af ladestedet. Det kræver en databehandleraftale. Hvor VoltEdge selv fastlægger formålet, fx afregning af elbilister, der betaler via app, er VoltEdge dataansvarlig | Mangler: skal afklares pr. kundetype og pr. formål |
| Konsekvensanalyse, DPIA (artikel 35) | Ladesessioner viser, hvor en bil var hvornår, og kan anses for lokationsdata. Det bør vurderes, om en DPIA er krævet, før rigtige kundedata kommer ind | Mangler |

Løsningen kalder i dag én ekstern tjeneste: ladestedets koordinater sendes til Open-Meteo for at hente
temperaturer (`app/weather.py`). Koordinaterne er ikke personoplysninger. Database og logs ligger hos Microsoft i
Azure-regioner i EU (valgt i `infra/deploy.ps1`), og Microsoft skal derfor med i databehandleraftalen som
underdatabehandler. Slås driftens webhook til (`NOTIFY_WEBHOOK_URL` i `app/notifier.py`, ikke sat i Azure i
dag), sendes varsler til en ekstern kanal, og et varsel om en ladestander i fejl indeholder id'et på den
afbrudte ladesession. Leverandøren af kanalen skal da vurderes på samme måde.

### Afvejning: event log over for sletning

`domain_events` er append-only (`app/domain/events.py`). Det giver den sporbarhed, driften og NIS2 har brug for,
men det er i spænding med opbevaringsbegrænsningen og retten til sletning (artikel 17), hvis events kan henføres
til en person. Vores valg er at holde personen ude af eventet: events har `session_id`, `charge_point_id`, tider
og effekt, men ingen bruger. Det er hurtigere og billigere end at bygge sletning ind i event loggen.

Valget løser ikke alt. Mønstret på en fast ladestander kan stadig pege på én person, også uden nøglen fra
Billing. Append-only skal derfor forstås som "ændres ikke", ikke som "gemmes for evigt": events skal have samme
opbevaringsfrist som ladesessionerne.

## 4. AI-forordningen

Fra prognose til handling er der tre dele (`app/domain/forecasting.py`). De klassificeres hver for sig med de
fem spørgsmål fra forløb 5, dag 5. Modellen er trænet og evalueret (`ml/train.py`, `ml/evaluering.md`) og beskrevet i modelkortet
(`docs/modelkort.md`). Modelversionen `lf-2026-12-10` blev sat i drift i production 13. december 2026. Mangler
eller fejler modellen, bruger API'et fallback.

| System | Klasse | Begrundelse | Krav |
|---|---|---|---|
| **Belastningsprognosen:** ML-model (gradient boosting, `ml/train.py`), der forudsiger ladestedets belastning time for time. Den anbefalede model forudsiger med vilje højt (95 %-kvantil) | **Minimal risiko** (kan blive høj, se nedenfor) | Har med maskinlæring lært sammenhænge af data og er efter vores vurdering et AI-system. Den er ikke en sikkerhedskomponent, fordi tildelingen begrænses af en fast regel uden for modellen | Ingen krav efter risikoklassen. Kun den generelle pligt til at støtte AI-færdigheder hos driften (artikel 4). Frivilligt: modelkort, logning og overvågning |
| **Fallback:** gennemsnit af samme ugedag og time de seneste fire uger (`SeasonalNaiveForecaster`) | **Ikke AI** | En fast beregning, mennesker har skrevet. Den lærer ikke | Uden for forordningen |
| **Spidslastplanen:** er prognosen for en time over 90 % af kapaciteten, er loftet 11 kW pr. bil, når effekten fordeles i den time (`PeakRiskPolicy`) | **Ikke AI** | En fast regel med en grænse (threshold). Den bruger modellens output, men udleder ikke noget selv | Uden for forordningen, men den bestemmer, hvad modellens output fører til |

### De fem spørgsmål for belastningsprognosen

Fallback og spidslastplanen stopper ved spørgsmål 1: de er faste regler, mennesker har skrevet, og derfor ikke
AI-systemer. Kun belastningsprognosen går videre til spørgsmål 2-5.

| # | Spørgsmål | Svar |
|---|---|---|
| 1 | Er det et AI-system? | **Ja, efter vores vurdering.** Modellen har med maskinlæring lært af data, hvordan den laver en forudsigelse (artikel 3, nr. 1, og betragtning 12). Kommissionens retningslinjer holder simple beregninger som et gennemsnit udenfor, og derfor er fallback ikke AI |
| 2 | Er brugen forbudt (artikel 5)? | **Nej.** Ingen social scoring, manipulation eller følelsesgenkendelse. Modellen ser kun timetal pr. ladested, ikke personer |
| 3 | Er brugen på listen i bilag III eller en del af et produkt i bilag I? | **Nej, efter vores vurdering.** Bilag III, punkt 2, gælder AI, der er tilsigtet anvendt som sikkerhedskomponent i blandt andet forsyningen af elektricitet. Modellen er ikke en sikkerhedskomponent (se nedenfor) og er derfor ikke omfattet. Undtagelsen for snævre eller forberedende opgaver (artikel 6, stk. 3) bliver derfor ikke aktuel. Bilag I er ikke relevant, for modellen er ikke en del af et produkt |
| 4 | Taler den med mennesker, eller laver den indhold (artikel 50)? | **Nej.** Output er tal til driften og til spidslastreglen |
| 5 | Ellers | **Minimal risiko.** Kun den generelle pligt om AI-færdigheder (artikel 4) gælder, resten er frivilligt |

**Udbyder og idriftsætter:** VoltEdge er begge dele, når VoltEdge selv driver ladestederne (samme forudsætning
som i afsnit 5). VoltEdge udvikler modellen og tager den i brug i eget navn (udbyder, artikel 3, nr. 3) og bruger
den i sin egen drift (idriftsætter, artikel 3, nr. 4). Kunderne og elbilisterne modtager en ladeydelse og er
ingen af delene. Driver en kunde selv systemet, kan kunden blive idriftsætter.

### Er modellen en sikkerhedskomponent i kritisk infrastruktur?

En sikkerhedskomponent har en sikkerhedsfunktion, det vil sige et tilsigtet formål om at forebygge eller begrænse
risici for personers sundhed og sikkerhed eller ejendom, eller også bringer dens svigt personer eller ejendom i
fare (artikel 3, nr. 14). AI, der udelukkende bruges til ikkesikkerhedsrelaterede aspekter af fx optimering af
ydeevne og tjenestens effektivitet, er ikke en sikkerhedskomponent (artikel 6, stk. 1a), medmindre et svigt vil
bringe sundhed og sikkerhed i fare (stk. 1b). Bestemmelserne har den ordlyd, Digital Omnibus gav dem
(forordning (EU) 2026/1744).

Hvorfor vi vurderer, at modellen ikke er en sikkerhedskomponent:

- **Modellen bestemmer ikke, hvor meget effekt der højst tildeles.** Det gør den faste regel i domænet: summen
  af tildelt effekt overstiger aldrig kapaciteten (`fair_share` og aggregatets invarianter i
  `app/domain/model.py`). Reglen gælder, uanset hvad prognosen siger, og er testet i `tests/test_domain.py` og
  `tests/test_concurrency.py`. Det, en ladestander faktisk trækker, styres hverken af reglen eller af modellen
  (afsnit 2, række 5). Fysisk er det installationens sikringer, der beskytter nettilslutningen.
- **Modellens formål er at skabe margin, ikke at håndhæve grænsen.** Den afgør kun, om effekten pr. bil skal
  begrænses på forhånd i spidslasttimerne (loft på 11 kW pr. bil).
- **Et svigt bringer ikke personer eller ejendom i fare.** Mangler eller fejler modellen, overtager fallback, og
  prognosen mærkes `source = "fallback"`. Det værste udfald af en forkert prognose er, at nogle biler lader
  langsommere end nødvendigt, eller at loftet ikke bliver sat i en spidslasttime. Så kører ladestedet uden
  margin, og trækker en ladestander samtidig mere end tildelt, kan en sikring springe, eller netselskabet kan
  opkræve effekttarif. Det er den omkostning, `ml/evaluering.md` regner med. Det er et driftstab, ikke en fare
  for personer.

Kommissionens høringsudkast til retningslinjer om højrisiko (maj 2026, ikke endelige og skrevet før Digital
Omnibus) har et eksempel, der ligner vores: et AI-system, der optimerer elnettet ved at forudsige
efterspørgslen, er ikke højrisiko, når sikkerhedsfunktionerne håndteres et andet sted. Vi bruger det kun som
støtte. Grundlaget er forordningens tekst.

### Hvad skal ændres, for at klassen ændres?

Modellen bliver højrisiko, hvis den får en sikkerhedsfunktion i elforsyningen, eller hvis et svigt kan bringe
sundhed og sikkerhed i fare. Det kunne ske på to måder:

- Prognosen erstatter den faste kapacitetsregel, så et forkert tal kan overbelaste nettilslutningen.
- VoltEdge leverer fleksibilitet til netselskabet, og prognosen styrer leverancen direkte uden et selvstændigt
  værn. At prognosen blot indgår i optimering, er ikke nok (artikel 6, stk. 1a).

Højrisiko-kravene for bilag III gælder fra 2. december 2027. Tabellen viser de vigtigste krav til udbyderen, og
hvad løsningen har i dag. Dertil kommer en brugsanvisning til driften (artikel 13) og idriftsætterens pligter
(artikel 26), blandt andet at gemme loggen i mindst seks måneder.

| Krav til højrisiko-AI | Findes | Mangler |
|---|---|---|
| Risikostyring (artikel 9) | Denne vurdering og evalueringen af, hvad fejl koster (`ml/evaluering.md`) | En løbende proces med en ejer |
| Data og datastyring (artikel 10) | Kvalitetsreglerne i afsnit 2 og kontrakten `FEATURES` mellem træning og drift. Evalueringen viser ydeevnen pr. type ladested | Træningsdata er syntetiske. Rigtige data skal undersøges for skævheder mellem ladesteder |
| Teknisk dokumentation (artikel 11) | `ml/evaluering.md` og modelkortet `docs/modelkort.md` | Dokumentation efter bilag IV |
| Logning (artikel 12) | Hver prognose gemmes i `load_forecasts` og som eventet `LoadForecastCreated` med `source`, `model_version` og `fallback_reason`. Kæden `LoadForecastCreated → PeakRiskDetected → PeakPlanApplied` er bundet sammen med `causation_id` (`forecast_and_plan()` i `app/service.py`) | Hvilke input modellen fik, hvem der startede prognosen, og en fastlagt opbevaringstid |
| Menneskeligt tilsyn (artikel 14) | Driften starter prognosen (`X-Operator-Key`). `PeakRiskDetected` skrives i loggen og sendes til driftens webhook, hvis den er sat op (`app/notifier.py`) | Driften kan ikke afvise eller ophæve en spidslastplan for ét ladested. Planen anvendes automatisk. I Azure er webhooken ikke sat op, så varslet er kun en loglinje |
| Nøjagtighed, robusthed og cybersikkerhed (artikel 15) | Fallback, og prognosen begrænses til det, ladestanderne fysisk kan levere | Overvågning af modellens nøjagtighed i drift. Modelfilen indlæses uden kontrol af, at den er uændret (`app/ml_adapter.py`). Loftet lægges først på, når effekten fordeles igen, så biler, der allerede lader, beholder deres effekt, indtil en ladesession starter eller slutter |

**Menneskeligt tilsyn i dag.** På trappen fra forløb 5 (information, anbefaling, handling med godkendelse,
handling med veto, fuld autonomi) ligger kæden fra prognose til spidslastplan på det øverste trin, fuld
autonomi, når prognosen først er startet: et menneske starter prognosen, men derefter anvendes planen uden
godkendelse og uden mulighed for veto. Loftet gælder kun i de spidslasttimer, prognosen udpegede (højst 24
timer frem), og planen bliver først erstattet eller ophævet, når driften laver en ny prognose. Et endpoint,
hvor driften kan ophæve planen for ét ladested, ville gøre det til "handling med veto". Det bør bygges, før
løsningen bruges hos kunder.

### Governance for modellen i drift

| Element (forløb 5, dag 5) | Status i løsningen |
|---|---|
| Ejer og godkendelse | Produktejeren for Load Management ejer modellen (afsnit 1). En ny modelversion kommer i drift gennem pull request, pipeline og godkendelse før production. Sådan kom `lf-2026-12-10` i drift 13. december 2026 |
| Modelkort | `docs/modelkort.md` beskriver formål, data, resultater, bias pr. ladestedstype, begrænsninger og gentræning. Risikoklassen dér er den samme som her: minimal risiko |
| Beslutningslog | Domain events viser prognosens kilde, modelversion og højeste time, og hvilken plan der fulgte. Hele prognosen time for time ligger i `load_forecasts`. Ingen af dem viser, hvem der startede prognosen |
| Overvågning | Mangler: ingen måling af nøjagtighed eller data drift i drift |
| AI-register | Mangler: tabellen øverst i dette afsnit er første udkast |
| AI-færdigheder (artikel 4) | Mangler: ingen oplæring af driften. Artikel 4 kræver foranstaltninger, der støtter AI-færdigheder, ikke et bestemt niveau. Målet er, at driften kan læse en prognose og kender dens begrænsninger, fx at modellen med vilje forudsiger højt, så de fleste varsler er falske, og at den ikke er evalueret på en vinter (`ml/evaluering.md`) |

### Afvejning

At behandle modellen som højrisiko fra start ville forsinke en funktion, der efter vores vurdering er minimal
risiko. Vi holder i stedet sikkerheden i en fast regel uden for modellen og logger hver prognose og plan. Det
koster noget: reglen er forsigtig og kan ikke udnytte en god prognose til at gå tættere på grænsen. Til gengæld
kan modellen udskiftes og forbedres hurtigt, uden at kapacitetsreglen påvirkes, og vurderingen "ikke højrisiko"
kan dokumenteres med henvisning til koden.

## 5. NIS2 og kritisk infrastruktur

### Er VoltEdge omfattet?

NIS2-direktivet ((EU) 2022/2555) stiller krav om cybersikkerhed til virksomheder i kritiske sektorer. Bilag I,
energi, elektricitet, nævner ladeoperatører direkte: "operatører af ladestationer, der er ansvarlige for
forvaltningen og driften af en ladestation, som leverer en ladetjeneste til slutbrugere [...]". Tre ting afgør, hvad
det betyder for VoltEdge:

| Spørgsmål | Regel | For VoltEdge |
|---|---|---|
| Hvilken dansk lov? | Energisektoren er undtaget fra den almindelige NIS 2-lov (lov nr. 434 af 6. maj 2025). Ladeoperatører hører under **lov om styrket beredskab i energisektoren** (lov nr. 258 af 6. marts 2025) og bekendtgørelse nr. 260 af 6. marts 2025, med Energistyrelsen som myndighed | Kravene kommer fra Energistyrelsen og omfatter også beredskab og fysisk sikring, ikke kun cybersikkerhed |
| Er VoltEdge operatør? | Loven gælder den, der har ansvaret for forvaltningen og driften af ladepunkterne | Casen beskriver VoltEdge som platformen, der styrer ladestanderne for kunderne. Vi lægger til grund, at VoltEdge er operatør. Leverer VoltEdge kun software, rammes selskabet i stedet af kundernes krav til deres leverandører |
| Væsentlig eller vigtig enhed? | Direktivet: en stor virksomhed er **væsentlig**, en mellemstor er **vigtig**. I Danmark inddeler Energistyrelsen desuden virksomhederne i niveau 1-5 | Kan ikke afgøres: casen oplyser hverken ansatte, omsætning eller samlet ladekapacitet. Er VoltEdge mindst mellemstor eller har mindst 25 MW, bliver selskabet efter vores læsning **væsentlig** |

Grænserne bag den sidste række: stor betyder mindst 250 ansatte, eller over 50 mio. euro i omsætning og over 43
mio. euro i balance. Mellemstor betyder mindst 50 ansatte, eller over 10 mio. euro i både omsætning og balance
(henstilling 2003/361/EF). I Danmark er en ladeoperatør på niveau 2, hvis den er mindst mellemstor eller har
mindst 25 MW samlet ladekapacitet, og højere kapacitet giver niveau 3-5. Små operatører er kun omfattet fra 25
MW. Vi læser bekendtgørelsen sådan, at niveau 2-5 er kritiske enheder (§ 115) og derfor regnes som væsentlige
(§ 114). Læsningen er ikke bekræftet af Energistyrelsen, som afgør niveauet.

Forskellen har betydning. Efter direktivet er væsentlige enheder under både forudgående og efterfølgende tilsyn
og har et højere bødeloft, mens vigtige enheder kun får efterfølgende tilsyn (artikel 32-34). I de danske
energiregler styrer niveauet, hvor ofte Energistyrelsen fører tilsyn. Kernekravene er de samme:

- **Ledelsen har ansvaret** for at godkende og føre tilsyn med sikkerhedsforanstaltningerne (artikel 20).
- **Risikostyring** med blandt andet hændelseshåndtering, driftskontinuitet, sikkerhed i forsyningskæden, sikker
  udvikling, adgangskontrol og multifaktor-login (artikel 21).
- **Underretning om væsentlige hændelser:** tidlig varsling inden for 24 timer, hændelsesunderretning inden for
  72 timer og en endelig rapport senest en måned efter (artikel 23). I Danmark går underretningen til
  Energistyrelsen.

Også uden for loven stiller kunderne kravene videre. Casen (A2) nævner robusthed, logning og adgangsstyring.

### Kravene og løsningens kontroller

| Krav (casen A2) | Kontrol i løsningen | Hvor | Mangler |
|---|---|---|---|
| Adgangsstyring | To adskilte nøgler efter mindste privilegium: `X-Device-Key` kan kun melde ladesessioner, målinger og fejl, `X-Operator-Key` kan oprette ladesteder, lave prognoser og læse events. Nøglerne har ingen standardværdi, skal være forskellige og sammenlignes i konstant tid | `app/security.py`, `app/config.py`, `tests/test_security.py` | Nøglerne er fælles. Der er ikke én identitet pr. ladestander eller pr. medarbejder, så en handling kan ikke føres tilbage til en person, og driften har intet multifaktor-login |
| Adgangsstyring i driften | Hemmeligheder pr. miljø i Key Vault, GitHub logger ind uden adgangskoder (OIDC), én databaserolle pr. miljø, og udrulning til production kræver godkendelse fra en anden end den, der startede den (GitHub Environment) | `infra/`, `.github/workflows/deploy.yml` | En administrator af repoet kan omgå godkendelsen. Databasen har et offentligt endpoint og skal i rigtig drift ligge på et privat netværk (`infra/main.bicep`) |
| Logning | Kald til API'et logges som én JSON-linje med tid, klientens IP-adresse, endpoint, statuskode og `request_id` (vellykkede kald til `/health` udelades), og afviste kald logges som sikkerhedshændelser. Domain events gemmes append-only med `causation_id`, så en beslutning kan spores tilbage | `app/main.py` (`audit_log`), `app/security.py`, `app/logging_setup.py`, `app/domain/events.py`, `app/persistence.py` | Loggen viser ikke, hvem der kaldte, fordi nøglerne er fælles. Append-only er kun sikret i koden, ikke i databasen. Logs gemmes i 30 dage |
| Robusthed | Rate limiting, fallback for model og vejr, optimistisk låsning med ét nyt forsøg, health check, og en fejlende notifikationskanal vælter ikke effekttildelingen. Production skalerer ikke ned til nul (mindst én instans) | `app/security.py`, `app/domain/forecasting.py`, `app/weather.py`, `app/service.py`, `app/notifier.py`, `infra/main.bicep` | Rate limiting tæller pr. instans. Ingen redundans: staging og production deler én databaseserver uden høj tilgængelighed, og backup gemmes i 7 dage uden geo-redundans. Tilbagerulning er en manuel kommando (README) |
| Sikker udvikling og forsyningskæde | Sikkerhedsscanningen i pipelinen kører på hver pull request: hemmeligheder (gitleaks), statisk analyse (bandit), kendte sårbarheder i afhængigheder (pip-audit) og angrebstest af den kørende API (OWASP ZAP). Dependabot åbner hver uge pull requests med opdateringer, og `main` er beskyttet: pipelinen skal være grøn før merge | `.github/workflows/ci-cd.yml`, `.github/dependabot.yml` | Ingen scanning af container-imaget. Fund fra OWASP ZAP stopper ikke pipelinen, men gemmes som rapport. Krav til leverandørerne af ladestandere og OCPP-gatewayen |
| Hændelseshåndtering | Overskredet nettilslutning, ladestander i fejl og varslet spidslast skrives i loggen og sendes til driftens webhook, hvis den er sat op. Alarmer på serverfejl og genstarter sender mail i production | `app/notifier.py`, `infra/modules/environment.bicep` | Webhooken er ikke sat op i Azure, og alarmerne går til den, der sidst udrullede, ikke til en vagt. Processen for underretning inden for 24 og 72 timer står i `docs/drift.md`, afsnit 3.5, men er ikke afprøvet |

### Afvejning: sikkerhed og compliance over for hastighed og forretningsbehov

| Valg | Hvad vi vandt | Hvad det koster | Hvorfor det er forsvarligt |
|---|---|---|---|
| Fælles API-nøgler i stedet for en identitet pr. ladestander og pr. bruger | Hurtig MVP og enkel integration med OCPP-gatewayen | Ingen sporbarhed til person, og en lækket nøgle rammer alle ladesteder | Kun acceptabelt i en MVP. Før drift som ladeoperatør skal det erstattes af certifikater pr. ladestander og personligt login med flere faktorer for driften |
| Godkendelse før production og sikkerhedsscanning på hver pull request | Fejl og sårbarheder fanges, før de når kunderne | Hver ændring tager længere tid at få i drift | Løsningen styrer effekt på kundernes nettilslutning. En fejl i production er dyrere end ventetiden |
| Append-only event log | Sporbarhed for drift og tilsyn | Spænding til GDPR's opbevaringsbegrænsning og ret til sletning | Personen holdes ude af events, og events får en opbevaringsfrist (afsnit 3) |
| Fast kapacitetsregel uden for ML-modellen | Modellen er ikke en sikkerhedskomponent og kan udvikles hurtigt | Mindre udnyttelse af nettilslutningen end en mere aggressiv styring | Kapacitetsgrænsen kan forklares og testes uden at kende modellen |
| 30 dages logs og 7 dages backup | Lave driftsomkostninger | For kort til at efterforske og genoprette efter en alvorlig hændelse | Kun forsvarligt i en MVP med syntetiske data. Skal sættes op, før rigtige kundedata kommer ind |

## Kilder

- Forordning (EU) 2024/1689 (AI-forordningen), som ændret ved forordning (EU) 2026/1744 af 8. juli 2026 (Digital
  Omnibus on AI).
- Kommissionens retningslinjer om definitionen af et AI-system (C(2025) 5053) og Kommissionens høringsudkast til
  retningslinjer om klassificering af højrisiko-AI-systemer (maj 2026, ikke vedtaget).
- Forordning (EU) 2016/679 (GDPR).
- Direktiv (EU) 2022/2555 (NIS2) og Kommissionens henstilling 2003/361/EF (størrelsesgrænserne).
- Lov nr. 434 af 6. maj 2025 (NIS 2-loven), lov nr. 258 af 6. marts 2025 om styrket beredskab i energisektoren og
  bekendtgørelse nr. 260 af 6. marts 2025 om modstandsdygtighed og beredskab i energisektoren.
- Undervisningsmaterialet fra forløb 5, dag 1 (governance) og dag 5 (etik, ansvar og governance).

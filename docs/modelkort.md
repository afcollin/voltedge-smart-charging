# Modelkort: belastningsprognosen

| | |
|---|---|
| **Model** | `lf-2026-12-10` (filen `models/load_forecast.joblib`) |
| **Type** | Gradient boosting, 95 %-kvantil (`HistGradientBoostingRegressor`, scikit-learn 1.9.1) |
| **Ejer** | Produktejeren for Load Management, som godkender en ny modelversion (som i `docs/governance.md`) |
| **Modelansvarlig** | Jonas Hundebøll Nielsen (træning, evaluering og dette modelkort) |
| **Risikoklasse (AI-forordningen)** | Minimal risiko, se begrundelsen nedenfor |
| **Træning og evaluering** | [ml/train.py](../ml/train.py), resultater i [ml/evaluering.md](../ml/evaluering.md) |

## Formål

Modellen forudsiger ladestedets belastning i kW time for time, op til 24 timer frem. Den understøtter én
beslutning:

> "Skal effekten pr. bil begrænses i de kommende timer, så ladestedet ikke overskrider sin nettilslutning?"

`PeakRiskPolicy` træffer beslutningen. Er prognosen over 90 % af nettilslutningen i en time, får ladestedet en
spidslastplan, hvor hver bil højst får 11 kW.

**Modellen må ikke bruges til:**
- **At vise den forventede belastning.** Modellen forudsiger et højt, men realistisk niveau, som belastningen
  skulle holde sig under i 95 % af timerne. API'ets felt `expected_kw` ligger derfor bevidst for højt. Power
  BI-rapporten bruger det ikke, men den leverede effekt fra datawarehouset. Skal prognosen vises senere, skal
  det fremgå, at den er et højt skøn.
- **At vurdere, om et ladested skal have større nettilslutning.** Det kræver en model, der forudsiger gennemsnittet.
- **At beskytte elnettet.** Det gør fordelingsreglen i domænet, uanset hvad modellen siger (se "Risikoklasse").

## Data og features

- **Træning:** 2025-01-01 til 2026-08-31, 6 ladesteder, 87.552 timer med målt temperatur fra Open-Meteo.
- **Test:** 2026-09-01 til 2026-11-30, 13.104 timer. Temperaturen er prognosen fra dagen før, fordi man i drift
  kun kender prognosen.
- **Belastningen er syntetisk** (`data/generate.py`). Kun temperaturen er rigtig.
- **Features:** de 10 `FEATURES` i `app/domain/forecasting.py`: time, ugedag, weekend, måned, temperatur,
  belastning for 24 og 168 timer siden, nettilslutning, antal ladestandere og ladestedstype.
- **Ingen personoplysninger:** modellen bruger kun den samlede belastning pr. ladested og time, ikke sessioner,
  kunder eller kontrakter.

## Resultater på testperioden

| | Modellen | Baseline (gennemsnit af samme ugedag og time i 4 uger) |
|---|---:|---:|
| Fundne spidslasttimer (recall) | **71 af 99 (72 %)** | 4 af 99 (4 %) |
| Rigtige alarmer (precision) | 22 % | 22 % |
| Unødige begrænsninger | 253 timer | 14 timer |
| Gennemsnitlig fejl (MAE) | 18,8 kW | **8,4 kW** |
| Omkostning med tænkte priser | **215.900 kr** | 479.200 kr |

Omkostningen bygger på tænkte priser: 5.000 kr for en overset spidslast og 300 kr for en unødig begrænsning.
Modellen har en større gennemsnitlig fejl end baseline, men den er valgt, fordi den finder spidslasttimerne.
Filen indeholder præcis den model, der er testet. Den er ikke trænet videre på testperioden.

## Bias pr. ladestedstype

| Type | Ladested | Spidslasttimer | Fundet | Omkostning: model / baseline |
|---|---|---:|---:|---:|
| Bolig (RESIDENTIAL) | VE-CPH-02 | 54 | 91 % | 68.800 / 253.600 kr |
| Bolig (RESIDENTIAL) | VE-CPH-01 | 34 | 62 % | 89.900 / 170.600 kr |
| Erhverv (FLEET) | VE-KOL-01 | 10 | 10 % | **52.200 / 50.000 kr** |
| P-hus (PARKING) | VE-ODE-01 | 1 | 0 % | 5.000 / 5.000 kr |
| Offentlig (PUBLIC) | VE-AAL-01 og VE-AAR-01 | 0 | – | 0 / 0 kr |

- **Modellen virker på boligladesteder**, hvor bilerne sættes til på samme tid hver aften.
- **I Kolding er den lidt dårligere end baseline.** Den finder 1 af 10 spidslasttimer og giver 24 unødige
  alarmer. Der er kun ét ladested af typen i data, så vi kan ikke se, om det gælder erhvervskunder generelt.
- **Beboerne på boligladestederne mærker de unødige begrænsninger.** Der var alarm på 54 (VE-CPH-01) og 64
  (VE-CPH-02) af de 91 testdage. Bilerne lader stadig, men langsommere.

## Begrænsninger

- **Resultaterne viser metoden, ikke VoltEdges virkelige træfsikkerhed**, fordi belastningen er syntetisk.
- **Vinteren er ikke testet.** En prognose på demodata gav 120 kW i Aarhus en decembermorgen, selv om ladestedet
  aldrig har været over 98 kW i data. Der kan altså komme flere unødige alarmer om vinteren.
- **Modellen rammer lidt lavere end lovet.** Belastningen lå under prognosen i 93 % af testtimerne, ikke 95 %.
- **Prognosen kan være højere end nettilslutningen.** Den begrænses kun til, hvad ladestanderne tilsammen kan
  levere. Det ændrer ikke beslutningen, for grænsen på 90 % er allerede overskredet.
- **Temperaturen betyder næsten intet i de syntetiske data.** Det kan være anderledes med rigtige data.
- **Nye ladesteder** har ingen historik. Modellen kan stadig give en prognose, men træfsikkerheden er ikke målt.

## Risikoklasse efter AI-forordningen

**Vurdering: minimal risiko, ikke højrisiko.** Klassifikationen skal være den samme som i gruppens
governance-dokument (issue #10).

Det afgørende spørgsmål er, om modellen er en *sikkerhedskomponent i forsyningen med elektricitet*. Så ville den
være højrisiko (bilag III, punkt 2). Det mener vi ikke, den er:

1. **Modellen har ingen direkte sikkerhedsfunktion.** `Site` og `fair_share` i `app/domain/model.py` sørger for,
   at den tildelte effekt aldrig overstiger nettilslutningen. Det gælder også, hvis modellen tager fejl eller
   mangler.
2. **En fejl giver et driftstab, ikke fare for personer.** Modellen kan kun udløse et loft på 11 kW pr. bil. Den
   kan ikke give en bil mere effekt, end fordelingsreglen tillader. En unødig alarm får bilerne til at lade
   langsommere. En overset spidslast kan koste en sprunget sikring eller en effekttarif, og det er de
   omkostninger, `ml/evaluering.md` regner med.
3. **Kommissionens høringsudkast peger samme vej.** Udkastet til retningslinjer om højrisiko (maj 2026, ikke
   vedtaget) nævner prognoser for energiforbrug til optimering af elnettet som et eksempel *uden for*
   højrisiko, fordi sikkerhedsfunktionerne håndteres et andet sted. Vi bruger det kun som støtte. Grundlaget er
   forordningens tekst, som i `docs/governance.md`.

**Det, der taler imod:** spidslastplanen træder i kraft automatisk, uden at et menneske godkender den. Får modellen
senere direkte indflydelse på nettilslutningen eller på netselskabets styring, skal klassifikationen laves om. Så
kan den blive højrisiko med krav om bl.a. risikostyring, dokumentation, logning og menneskeligt tilsyn. De krav
gælder fra 2. december 2027, efter at fristen er udskudt.

**Roller:** VoltEdge er både udbyder (udvikler modellen) og idriftsætter (bruger den i egen drift).

**Det gør vi alligevel**, selv om det ikke er et krav:
- Hver prognose gemmes i `domain_events` med modelversion, og spidslastplanen peger tilbage på den prognose, der
  udløste den.
- `/health` viser, hvilken model der kører.
- Fejler modellen, bruges fallback, og det skrives i loggen.

Kilder: [AI-forordningen, (EU) 2024/1689](https://eur-lex.europa.eu/eli/reg/2024/1689/oj),
[Kommissionens eksempler på kritisk infrastruktur fra høringsudkastet](https://ai-act-service-desk.ec.europa.eu/en/critical-infrastructure)
og [White & Case om den udskudte frist](https://www.whitecase.com/insight-alert/eu-ai-omnibus-enters-force-amending-ai-act).

## Drift og gentræning

**Modellen trænes igen, når:**
- der er kommet tre måneders nye data,
- modellen finder under 60 % af spidslasttimerne på boligladestederne over en måned (foreslået grænse),
- `FEATURES`, scikit-learn-versionen eller forholdet mellem de to priser ændres, eller
- der kommer en ny type ladested.

**Modellen er allerede klar til at blive trænet igen.** Den kender kun data til 31. august 2026. Vi afleverer
alligevel den testede model, for en model trænet på september-november ville ikke have en testperiode tilbage.

**Sådan gøres det:**
1. Flyt datoerne for træning, validering og test øverst i `ml/train.py`, og hent nye vejrprognoser med
   `python -m ml.train --hent-vejrprognoser`.
2. Kør `python -m ml.train --gem-model`. Den nye fil får dagens dato som version.
3. Sammenlign med tallene her. Opdatér modelkortet, og aflevér filen som pull request. `tests/test_ml_model.py`
   tjekker, at API'et kan bruge den.

**Går det galt i drift:** rul tilbage til det forrige image. Mangler modelfilen, eller kan den ikke indlæses, kører
prognosen videre på fallback.

**Vær opmærksom på:** når spidslastplanerne er i drift, påvirker de selv belastningen. Nye data viser derfor færre
spidser, end der ville have været uden planerne. Ved gentræning skal timer med en aktiv plan markeres, ellers
lærer modellen, at spidserne er forsvundet.

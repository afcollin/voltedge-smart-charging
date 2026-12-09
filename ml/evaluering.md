# Evaluering af belastningsmodellen

Issue #2, dag 1. Tallene og figurerne kommer fra `python -m ml.train` (se docstringen i [train.py](train.py)) og
kan genskabes præcist: data er deterministiske (seed 42), og modellerne har faste seeds.

## Den beslutning, modellen understøtter

> "Skal effekten pr. bil begrænses i de kommende timer, så ladestedet ikke overskrider sin nettilslutning?"

Beslutningen træffes af `PeakRiskPolicy` i `app/domain/forecasting.py`: overstiger prognosen **90 % af
nettilslutningen** i en time, er timen spidslast, og hver bil må højst få 11 kW. Modellen skal altså først og
fremmest kunne se spidslasttimerne komme. En lille gennemsnitlig fejl er ikke nok.

## Data og opdeling

- **Data:** `data/synthetic/site_hourly_load.csv`, 6 ladesteder × 16.776 timer (2025-01-01 → 2026-11-30, UTC).
  Target er `delivered_kw` (leveret effekt i timen). Temperaturen er rigtige målinger fra Open-Meteo.
  **Bemærk:** testen bruger den målte temperatur i prognosetimen, som man ikke kender på forhånd i drift (se
  afsnittet "Temperaturen: målt i testen, prognose i drift" nedenfor).
- **Features:** de 10 `FEATURES` fra domænet, bygget med `build_features()`, så træning og drift er ens:
  time, ugedag, weekend, måned, temperatur, belastning for 24 og 168 timer siden, nettilslutning, antal
  ladestandere og ladestedstype.
- **Tidsbaseret split:** træning 2025-01-01 → 2026-08-31 (87.552 timer), test 2026-09-01 → 2026-11-30 (13.104
  timer). Tilfældig opdeling ville lade modellen lære af timer *efter* dem, den testes på (data leakage).
- **Spidslast er sjælden:** 99 af 13.104 testtimer (0,8 %). De ligger mest på boligladestederne i København
  (VE-CPH-01 og VE-CPH-02), hvor mange kommer hjem og sætter bilen til samtidig om aftenen.

## Modeller

| Model | Hvad den gør |
|---|---|
| Baseline (sæson-naiv) | `SeasonalNaiveForecaster` fra domænet: gennemsnit af samme ugedag og time de seneste 4 uger. Det er også fallback i drift. |
| Lineær regression | Median-imputering af manglende lag-værdier + `LinearRegression`. |
| Gradient boosting | `HistGradientBoostingRegressor` (håndterer selv NaN). Minimerer den kvadrerede fejl, dvs. forudsiger gennemsnittet. |
| Gradient boosting (kvantil) | Samme model, men `loss="quantile"`: forudsiger en høj kvantil af belastningen, et "dårligt, men realistisk" scenarie. |

Alle prognoser klippes til [0, ladestandernes samlede maks.] ligesom i `LoadForecastService`, så
evalueringen svarer til drift.

## Evaluering i kroner

Fejlene koster forskelligt. Beløbene er **tænkte** og ikke VoltEdges rigtige tal (som på forløb 5 dag 3):

| Fejl | Hvad sker der | Tænkt pris |
|---|---|---:|
| Overset spidslast (falsk negativ) | Nettilslutningen overbelastes: sikring springer, eller netselskabet opkræver effekttarif | 5.000 kr |
| Unødig begrænsning (falsk positiv) | Bilerne lader langsommere uden grund, og kunderne bliver utilfredse | 300 kr |

## Valg af kvantil (på valideringsdata, ikke testdata)

Kvantilen vælges ved at træne på 2025-01-01 → 2026-06-30 og evaluere på 2026-07-01 → 2026-08-31. Begge
perioder ligger i træningsperioden, så testperioden bruges kun til den endelige måling.

| Kvantil | MAE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |
|---:|---:|---:|---:|---:|---:|---:|
| 80 % | 9,65 | 8 % | 25 % | 45 | 12 | 228.600 kr |
| 90 % | 13,60 | 31 % | 21 % | 34 | 56 | 186.800 kr |
| **95 %** | 18,41 | 67 % | 20 % | 16 | 130 | **119.000 kr** |
| 97,5 % | 23,22 | 84 % | 13 % | 8 | 277 | 123.100 kr |

95 %-kvantilen har den laveste omkostning og bruges i sammenligningen nedenfor.

## Resultater på testdata (sep.-nov. 2026)

| Model | MAE (kW) | RMSE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline (sæson-naiv) | 8,44 | 13,71 | 4 % | 22 % | 95 | 14 | 479.200 kr |
| Lineær regression | 9,51 | 14,80 | 0 % | – | 99 | 0 | 495.000 kr |
| Gradient boosting | **8,18** | **13,00** | 0 % | – | 99 | 0 | 495.000 kr |
| Gradient boosting (kvantil 95 %) | 18,61 | 23,90 | **74 %** | 21 % | 26 | 267 | **210.100 kr** |

"–" betyder, at modellen aldrig forudsagde spidslast, så precision ikke kan beregnes. Tabellen er målt med
**kendt fremtidig temperatur** (bedste tilfælde), se næste afsnit.

### Temperaturen: målt i testen, prognose i drift

I testdata står den temperatur, der faktisk blev **målt** i prognosetimen. I drift kender vi den ikke på
forhånd: `OpenMeteoWeather` leverer en **vejrprognose**, og falder API'et ud, bruger `ClimateNormalWeather`
normaltemperaturen. Testen ovenfor har altså adgang til en oplysning, der ikke findes, når beslutningen træffes
(påpeget i Simons review af PR #11). Vi har ikke historiske vejrprognoser for perioden, så vi har målt, hvor
følsom kvantilmodellen er for temperaturen. Modellen trænes én gang, og kun temperaturen i testdata skiftes ud
(`temperature_sensitivity()` i [train.py](train.py)):

| Temperatur i test | MAE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |
|---|---:|---:|---:|---:|---:|---:|
| Målt temperatur (kendt fremtid, bedste tilfælde) | 18,61 | 74 % | 21 % | 26 | 267 | 210.100 kr |
| Målt + tænkt prognosefejl (spredning 2 °C) | 18,67 | 71 % | 21 % | 29 | 266 | 224.800 kr |
| Normaltemperatur (fallback i drift, ingen prognose) | 18,57 | 73 % | 22 % | 27 | 258 | 212.400 kr |

En rigtig vejrprognose for de næste timer ligger mellem de to yderpunkter "målt" og "normaltemperatur". I
alle tre tilfælde koster kvantilmodellen 210.000-225.000 kr, under halvdelen af baselines 479.200 kr (baseline
bruger ikke temperaturen). Konklusionen holder altså, men omkostningen i drift skal forventes at være op til
ca. 15.000 kr højere end hovedtabellen. At normaltemperaturen næsten er lige så god, viser også, at
temperaturen kun betyder lidt i de syntetiske data. Tidspunktet og belastningen i går og for en uge siden
betyder mere.

### Pr. ladested (bias pr. ladestedstype)

| Ladested | Type | Spidslasttimer | Baseline | Gradient boosting | Kvantil 95 %: recall | Kvantil 95 %: omkostning |
|---|---|---:|---:|---:|---:|---:|
| VE-AAL-01 | PUBLIC | 0 | MAE 7,97 | MAE 7,56 | – | 0 kr |
| VE-AAR-01 | PUBLIC | 0 | MAE 9,82 | MAE 9,16 | – | 0 kr |
| VE-CPH-01 | RESIDENTIAL | 34 | MAE 6,49 | MAE 6,45 | 62 % | 92.300 kr |
| VE-CPH-02 | RESIDENTIAL | 54 | MAE 8,61 | MAE 8,52 | 93 % | 64.400 kr |
| VE-KOL-01 | FLEET | 10 | MAE 8,41 | MAE 8,26 | 20 % | 48.400 kr |
| VE-ODE-01 | PARKING | 1 | MAE 9,34 | MAE 9,15 | 0 % | 5.000 kr |

Den fulde tabel med alle fire modeller pr. ladested skrives af `python -m ml.train`.

![MAE pr. ladested og model](figurer/mae_pr_ladested.png)

*Figur 1: Gennemsnitlig fejl (MAE) pr. ladested. Gradient boosting har den laveste fejl overalt, mens
kvantilmodellen ligger højest, fordi den bevidst forudsiger over gennemsnittet.*

![Prognose mod faktisk belastning en uge på VE-CPH-02](figurer/uge_med_spidslast.png)

*Figur 2: En uge på VE-CPH-02 (boligladested) med flere spidslasttimer. Kun kvantilmodellen (rød) krydser
spidslastgrænsen på 99 kW, når den faktiske belastning (sort) gør det.*

## Fortolkning

1. **Den laveste gennemsnitlige fejl giver ikke den bedste beslutning.** Almindelig gradient boosting slår
   baseline på MAE og RMSE på alle seks ladesteder, men finder ikke én eneste af de 99 spidslasttimer. Den
   forudsiger gennemsnittet, og gennemsnittet når sjældent op over 90 % af kapaciteten. Kvantilmodellen har en
   mere end dobbelt så stor MAE, men finder 74 % af spidslasttimerne og koster mindre end halvdelen af baseline
   (210.100 kr mod 479.200 kr).
2. **Prisen er flere unødige begrænsninger:** 267 i testperioden, dvs. ca. 4 ud af 5 alarmer er falske. Med
   de tænkte priser kan det betale sig, fordi en overset spidslast koster mere end 16 unødige begrænsninger.
   Ændres forholdet mellem priserne, skal kvantilen vælges igen.
3. **Lineær regression er dårligst.** Den behandler fx timen som et tal fra 0 til 23 og kan derfor ikke se, at
   belastningen topper om aftenen og falder igen om natten. En træbaseret model kan se den slags mønstre.
4. **Bias pr. ladestedstype:** modellen er god på boligladesteder (RESIDENTIAL, 62-93 % recall), hvor
   spidserne følger et fast døgnmønster. På erhvervsladestedet i Kolding (FLEET, 20 %) og P-huset i Odense
   (PARKING, 1 spidslasttime) er spidserne sjældne og uregelmæssige, så modellen ser dem dårligt komme.

## Anbefaling til dag 2

Brug **gradient boosting med 95 %-kvantil** som driftsmodel i `models/load_forecast.joblib`, for den
understøtter beslutningen bedst målt i kroner, også når temperaturen ikke er kendt på forhånd (ca. 210.000-225.000
kr mod baselines 479.200 kr). Beløbene er målt på syntetiske data med tænkte priser og er et estimat af
størrelsesordenen, ikke en forventet besparelse. Den overholder modelkontrakten i `app/ml_adapter.py`, fordi den
stadig forudsiger kW pr. time med de samme `FEATURES`. Til den taktiske BI-beslutning ("har ladestedet brug for
en større nettilslutning?") er en model, der forudsiger gennemsnittet, mere retvisende. Det noteres i
modelkortet.

## Begrænsninger

- Data er **syntetiske** (`data/generate.py`), kun temperaturen er rigtig. Resultaterne viser metoden, ikke
  VoltEdges virkelige træfsikkerhed.
- Testen kender den **målte temperatur** i prognosetimen, drift kun en vejrprognose. Følsomhedsanalysen
  ovenfor erstatter ikke en evaluering med rigtige historiske vejrprognoser (fx Open-Meteos
  *Historical Forecast API*). Den kan laves senere, hvis temperaturen skal betyde mere i modellen.
- 99 spidslasttimer i testperioden er få. Recall på enkelte ladesteder (fx 1 time i Odense) er derfor usikker.
- Testperioden er efterår. Modellen er ikke målt på en vinter, hvor kulde giver længere ladesessioner.
- Prognosen bruger belastningen for 24 og 168 timer siden. Prognoser mere end 24 timer frem kender ikke
  "i går", så de vil være mindre præcise end målt her.

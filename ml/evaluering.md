# Evaluering af belastningsmodellen

Issue #2, dag 1. Tallene og figurerne kommer fra `python -m ml.train` (se docstringen i [train.py](train.py)) og
kan genskabes præcist: data er deterministiske (seed 42), vejrprognoserne ligger i en fil, og modellerne har faste
seeds.

## Den beslutning, modellen understøtter

> "Skal effekten pr. bil begrænses i de kommende timer, så ladestedet ikke overskrider sin nettilslutning?"

Beslutningen træffes af `PeakRiskPolicy` i `app/domain/forecasting.py`: overstiger prognosen **90 % af
nettilslutningen** i en time, er timen spidslast, og hver bil må højst få 11 kW. Modellen skal altså først og
fremmest kunne se spidslasttimerne komme. En lille gennemsnitlig fejl er ikke nok.

## Data og opdeling

- **Data:** `data/synthetic/site_hourly_load.csv`, 6 ladesteder × 16.776 timer (2025-01-01 → 2026-11-30, UTC).
  Target er `delivered_kw` (leveret effekt i timen).
- **Temperatur:** træningen bruger den **målte** temperatur fra Open-Meteo. Validering og test bruger den
  temperatur, man **kendte dagen før**: Open-Meteos arkiv af gamle prognoser (Previous Runs API,
  `temperature_2m_previous_day1`), gemt i `data/external/weather_forecast_hourly.csv`. I drift får
  `PeakRiskPolicy` jo kun en vejrprognose, så den målte temperatur ville gøre resultatet for godt. Se afsnittet
  om temperaturen nedenfor.
- **Features:** de 10 `FEATURES` fra domænet, bygget med `build_features()`, så træning og drift er ens:
  time, ugedag, weekend, måned, temperatur, belastning for 24 og 168 timer siden, nettilslutning, antal
  ladestandere og ladestedstype. Kun kilden til temperaturen skifter, ikke `FEATURES`.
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

Kvantilen vælges ved at træne på 2025-01-01 → 2026-06-30 og evaluere på 2026-07-01 → 2026-08-31 med
prognosetemperaturen. Begge perioder ligger i træningsperioden, så testperioden bruges kun til den endelige
måling.

| Kvantil | MAE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |
|---:|---:|---:|---:|---:|---:|---:|
| 80 % | 9,63 | 10 % | 19 % | 44 | 21 | 226.300 kr |
| 90 % | 13,62 | 41 % | 21 % | 29 | 74 | 167.200 kr |
| **95 %** | 18,32 | 69 % | 19 % | 15 | 142 | **117.600 kr** |
| 97,5 % | 23,30 | 82 % | 12 % | 9 | 280 | 129.000 kr |

95 %-kvantilen har den laveste omkostning og bruges i sammenligningen nedenfor.

## Resultater på testdata (sep.-nov. 2026, prognosetemperatur)

| Model | MAE (kW) | RMSE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline (sæson-naiv) | 8,44 | 13,70 | 4 % | 22 % | 95 | 14 | 479.200 kr |
| Lineær regression | 9,51 | 14,80 | 0 % | – | 99 | 0 | 495.000 kr |
| Gradient boosting | **8,15** | **12,98** | 0 % | – | 99 | 0 | 495.000 kr |
| Gradient boosting (kvantil 95 %) | 18,77 | 24,13 | **72 %** | 22 % | 28 | 253 | **215.900 kr** |

"–" betyder, at modellen aldrig forudsagde spidslast, så precision ikke kan beregnes. Alle tal bygger på den
temperatur, man kendte dagen før, ligesom i drift.

### Temperaturen: prognose eller måling?

Simons review af PR #11 påpegede, at den første version af evalueringen brugte den målte temperatur i selve
prognosetimen. Det er en oplysning, man ikke har, når beslutningen træffes. Nu bruger validering og test
prognosen fra dagen før. Den afviger i gennemsnit 0,9 °C fra målingen i testperioden (højst 5,4 °C).
`temperature_sensitivity()` i [train.py](train.py) viser, hvad valget af temperatur betyder for kvantilmodellen:

| Temperatur i test | MAE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |
|---|---:|---:|---:|---:|---:|---:|
| **Prognose fra dagen før (som i drift, hovedtal)** | 18,77 | 72 % | 22 % | 28 | 253 | **215.900 kr** |
| Målt temperatur (kendt fremtid, øvre grænse) | 18,84 | 73 % | 22 % | 27 | 262 | 213.600 kr |
| Normaltemperatur (fallback, hvis vejr-API'et er nede) | 18,78 | 72 % | 22 % | 28 | 253 | 215.900 kr |

Tallet med målt temperatur er en **øvre grænse** for, hvor godt modellen kan gøre det. Med prognosen fra dagen
før overser den én spidslasttime mere og koster 2.300 kr mere. Selv uden vejrprognose (normaltemperatur) koster
den det samme. **Anbefalingen af kvantilmodellen holder derfor**: den koster under halvdelen af baseline
(215.900 kr mod 479.200 kr), og baseline bruger slet ikke temperaturen. Den lille forskel viser også, at
temperaturen kun betyder lidt i de syntetiske data. Tidspunktet og belastningen i går og for en uge siden betyder
mere.

### Pr. ladested (bias pr. ladestedstype)

| Ladested | Type | Spidslasttimer | Baseline | Gradient boosting | Kvantil 95 %: recall | Kvantil 95 %: omkostning |
|---|---|---:|---:|---:|---:|---:|
| VE-AAL-01 | PUBLIC | 0 | MAE 7,98 | MAE 7,58 | – | 0 kr |
| VE-AAR-01 | PUBLIC | 0 | MAE 9,83 | MAE 9,15 | – | 0 kr |
| VE-CPH-01 | RESIDENTIAL | 34 | MAE 6,47 | MAE 6,42 | 62 % | 89.900 kr |
| VE-CPH-02 | RESIDENTIAL | 54 | MAE 8,61 | MAE 8,53 | 91 % | 68.800 kr |
| VE-KOL-01 | FLEET | 10 | MAE 8,41 | MAE 8,18 | 10 % | 52.200 kr |
| VE-ODE-01 | PARKING | 1 | MAE 9,35 | MAE 9,07 | 0 % | 5.000 kr |

Den fulde tabel med alle fire modeller pr. ladested skrives af `python -m ml.train`.

![MAE pr. ladested og model](figurer/mae_pr_ladested.png)

*Figur 1: Gennemsnitlig fejl (MAE) pr. ladested i testperioden sep.-nov. 2026 (lavere er bedre). Gradient
boosting har den laveste fejl overalt, mens kvantilmodellen ligger højest, fordi den bevidst forudsiger over
gennemsnittet.*

![Prognose mod faktisk belastning en uge på VE-CPH-02](figurer/uge_med_spidslast.png)

*Figur 2: Prognose mod faktisk belastning på VE-CPH-02 (boligladested) i ugen med flest spidslasttimer. Kun
kvantilmodellen (rød) krydser spidslastgrænsen på 99 kW, når den faktiske belastning (sort) gør det.*

Figurerne er lavet i trykstørrelse til rapporten: 16 cm brede, skrift på mindst 8 pt og 300 dpi. De har ingen
titel i billedet, for billedteksten i rapporten bærer titlen.

## Fortolkning

1. **Den laveste gennemsnitlige fejl giver ikke den bedste beslutning.** Almindelig gradient boosting slår
   baseline på MAE og RMSE på alle seks ladesteder, men finder ikke én eneste af de 99 spidslasttimer. Den
   forudsiger gennemsnittet, og gennemsnittet når sjældent op over 90 % af kapaciteten. Kvantilmodellen har en
   mere end dobbelt så stor MAE, men finder 72 % af spidslasttimerne og koster mindre end halvdelen af baseline
   (215.900 kr mod 479.200 kr).
2. **Prisen er flere unødige begrænsninger:** 253 i testperioden, dvs. ca. 4 ud af 5 alarmer er falske. Med
   de tænkte priser kan det betale sig, fordi en overset spidslast koster mere end 16 unødige begrænsninger.
   Ændres forholdet mellem priserne, skal kvantilen vælges igen.
3. **Lineær regression er dårligst.** Den behandler fx timen som et tal fra 0 til 23 og kan derfor ikke se, at
   belastningen topper om aftenen og falder igen om natten. En træbaseret model kan se den slags mønstre.
4. **Bias pr. ladestedstype:** modellen er god på boligladesteder (RESIDENTIAL, 62-91 % recall), hvor
   spidserne følger et fast døgnmønster. På erhvervsladestedet i Kolding (FLEET, 10 %) og P-huset i Odense
   (PARKING, 1 spidslasttime) er spidserne sjældne og uregelmæssige, så modellen ser dem dårligt komme. I
   Kolding koster kvantilmodellen endda lidt mere end baseline (52.200 kr mod 50.000 kr), fordi den giver
   unødige alarmer uden at finde spidserne. Det skal stå i modelkortet.

## Anbefaling til dag 2

Brug **gradient boosting med 95 %-kvantil** som driftsmodel i `models/load_forecast.joblib`, for den
understøtter beslutningen bedst målt i kroner, også når den kun kender prognosetemperaturen (215.900 kr mod
baselines 479.200 kr). Beløbene er målt på syntetiske data med tænkte priser og er et estimat af
størrelsesordenen, ikke en forventet besparelse. Den overholder modelkontrakten i `app/ml_adapter.py`, fordi den
stadig forudsiger kW pr. time med de samme `FEATURES`. Til den taktiske BI-beslutning ("har ladestedet brug for
en større nettilslutning?") er en model, der forudsiger gennemsnittet, mere retvisende. Det noteres i
modelkortet.

## Begrænsninger

- Data er **syntetiske** (`data/generate.py`), kun temperaturen er rigtig. Resultaterne viser metoden, ikke
  VoltEdges virkelige træfsikkerhed.
- Prognosetemperaturen er prognosen fra **dagen før**. Ser driften flere dage frem, bliver vejrprognosen
  dårligere, men temperaturen betyder så lidt for modellen, at det næppe ændrer konklusionen.
- 99 spidslasttimer i testperioden er få. Recall på enkelte ladesteder (fx 1 time i Odense) er derfor usikker.
- Testperioden er efterår. Modellen er ikke målt på en vinter, hvor kulde giver længere ladesessioner.
- Prognosen bruger belastningen for 24 og 168 timer siden. Prognoser mere end 24 timer frem kender ikke
  "i går", så de vil være mindre præcise end målt her.

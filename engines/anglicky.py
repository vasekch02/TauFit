"""Anglické texty výstupů (grafy, exportované tabulky, metodika).

Aplikace i její pracovní soubory zůstávají česky; překládá se jen při zápisu výstupu. Hotové soubory se nemění.
translate(text)      – česká věta/stav z klasifikace, statistiky … → anglicky (čísla a jména sérií zůstanou)
export_csv(...)      – zapíše tabulku s anglickými názvy sloupců a hodnotami
read_export(path)    – načte tabulku zpět s českými klíči (starou českou i novou anglickou)
Vzory: {} = proměnná část (číslo, jméno, vnořený text – přeloží se zvlášť).
Pokrytí hlídá tests/check_anglicky.py: nový český text bez překladu test shodí.
"""
from __future__ import annotations

import re
from functools import lru_cache

STYLE = "taufit-plot-en1"          # značka v PNG: graf už je v aktuální anglické podobě
CZECH = re.compile("[áčďéěíňóřšťúůýžÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ]")


def png_metadata(note=""):
    return {"Comment": f"{STYLE} {note}".strip()}


def is_english_plot(path, note=""):
    """note: graf musí mít i tuto doplňkovou značku (např. vyznačené násobky frekvencí)."""
    try:
        with open(path, "rb") as stream:
            return f"{STYLE} {note}".strip().encode() in stream.read(4096)
    except OSError:
        return False


# Celé hodnoty (ne části vět).
EXACT = {
    "ano": "yes", "ne": "no", "nevyhodnoceno": "not evaluated", "nelze": "not possible", "žádný": "none", "žádná": "none", "žádné": "none",
    "chybí": "missing", "aktuální": "current", "zastaralé": "outdated", "nespuštěno": "not run", "shoda": "agreement", "neshoda": "disagreement",
    "nesouhlas": "disagreement", "podporuje": "supports", "v rozporu": "conflict", "stabilní": "stable", "nestabilní": "unstable",
    "konstanta": "constant", "přímka": "line", "bez trendu": "no trend", "dobrý": "good", "špatný": "bad", "ke kontrole": "to check",
    "vše": "all", "vyhodnoceno": "evaluated", "jen A": "A only", "jen f": "f only", "A i f": "A and f", "ne na mezi": "not at the bound",
    "bily": "white noise", "korelovany": "correlated noise", "zazneje": "beating", "vlastni": "intrinsic variations", "citlivost": "sensitivity", "neposouzeno": "not reviewed",
}
ONLY_WHOLE = {"ano", "ne", "nelze", "bily", "korelovany", "zazneje", "vlastni", "citlivost", "jen A", "jen f", "A i f"}   # v delší větě se nehledají

# Části vět a šablony.
TEXTS = {
    # třídy a kvalita
    "velmi silný kandidát": "very strong candidate", "pravděpodobný kandidát": "probable candidate", "nejednoznačný případ": "ambiguous case",
    "bez průkazné detekce": "no significant detection", "nedostatečná data": "insufficient data", "dosud nevyhodnoceno": "not evaluated yet",
    "dobře určená": "well determined", "nejednoznačná": "ambiguous", "nelze posoudit": "cannot be assessed",
    "surové chyby": "raw errors", "přeškálované chyby (√χ²_red)": "rescaled errors (√χ²_red)", "přeškálované chyby": "rescaled errors",
    "návrh aplikace": "application proposal", "ruční verdikt": "manual verdict", "hodnocení fitu: Dobrý": "fit rating: good", "ruční kontrola v TauFitu": "manual inspection in TauFit",
    "lineární trend každé série": "linear trend per series",
    "Pracovní prahy uživatele pro předvýběr. Nejsou to publikovaná kritéria ani výsledek kalibrace.":
        "User's working thresholds for pre-selection. They are neither published criteria nor the result of a calibration.",
    # módy
    "blízký pík pod rozlišením reference": "close peak below the reference resolution", "slabý mód (A/σA = {})": "weak mode (A/σA = {})",
    "slabý mód": "weak mode", "slabý signál": "weak signal", "protifáze": "antiphase",
    "špatně určená fáze": "poorly constrained phase", "špatně podmíněná reference": "ill-conditioned reference",
    "frekvence na mezi zpřesnění": "frequency at the refinement bound", "neplatná nebo chybějící chyba škály": "invalid or missing scale error",
    "χ²_red módu chybí: chyba nepřeškálována": "χ²_red of the mode missing: error not rescaled",
    "nejbližší pík {} d⁻¹, 1/T segmentu {} d⁻¹": "nearest peak {} d⁻¹, segment 1/T {} d⁻¹",
    "blízký pík pod 1/T segmentu (riziko záznějů)": "close peak below the segment 1/T (risk of beating)",
    "harmonická/kombinační frekvence ({})": "harmonic/combination frequency ({})",
    "Podmíněná kontrola při fixní společné orbitě; chyby orbity nejsou zahrnuty.": "Conditional check with the common orbit fixed; orbit errors are not included.",
    "Fit neobsahuje χ² modelu bez orbity (starší výsledek bez diagnostik).": "The fit does not contain χ² of the no-orbit model (older result without diagnostics).",
    "Neúplné nebo neplatné χ², N či počet parametrů. Porovnání vyžaduje N > k₁ ≥ 5 a nezáporná χ².":
        "Incomplete or invalid χ², N or number of parameters. The comparison requires N > k₁ ≥ 5 and non-negative χ².",
    # kvalita orbity
    "Parametry orbity": "Orbital parameters", "fit nemá parametry orbity": "the fit has no orbital parameters",
    "x = a₁ sin i / c je určené (x/σx, přeškálované chyby)": "x = a₁ sin i / c is constrained (x/σx, rescaled errors)",
    "x = a₁ sin i / c je určené (x/σx)": "x = a₁ sin i / c is constrained (x/σx)", "surové x/σx = {}, σ × {}": "raw x/σx = {}, σ × {}",
    "Časová základna / perioda (počet orbit)": "Time baseline / period (number of orbits)",
    "Největší mezera v orbitální fázi": "Largest gap in orbital phase",
    "Konkurenční perioda (nejmenší Δχ² proti nejlepší)": "Competing period (smallest Δχ² relative to the best one)",
    "P_max = základna/2: perioda na mezi je vynucena nastavením (dvě orbity).": "P_max = baseline/2: the period at the bound is imposed by the settings (two orbits).",
    "Perioda není na hranici hledání": "Period is not at the search boundary",
    "Excentricita není u horní meze": "Eccentricity is not near the upper bound", "e_max neznámé": "e_max unknown",
    "Kovariance parametrů je úplná (bez degenerace)": "Parameter covariance has full rank (no degeneracy)",
    "plná hodnost": "full rank", "hodnost {}/{}": "rank {}/{}", "Redukované χ² orbitálního modelu": "Reduced χ² of the orbital model",
    "Nejdelší použitý segment má {} d.": "The longest segment used is {} d.",
    "Starší fit rozlišuje jen mez 10 % P.": "An older fit only records the 10 % P limit.",
    "Pro zvolený práh je potřeba nový fit se záznamem délky segmentů.": "The chosen threshold needs a new fit that records the segment lengths.",
    "Nejdelší segment vůči orbitální periodě": "Longest segment relative to the orbital period",
    "Perioda není blízko ½, 1 nebo 2 let (cyklus pozorování TESS)": "Period is not close to ½, 1 or 2 years (TESS observing cycle)",
    "{} % od {} d": "{} % from {} d",
    "Perioda kolem roku může být alias ročních mezer v datech; ověř ručně (periodogram, okno).":
        "A period near one year can be an alias of the yearly gaps in the data; verify manually (periodogram, window).",
    "Téměř kruhová orbita: ω a T₀ nejsou spolehlivě určeny (perioda může být dobrá).":
        "Nearly circular orbit: ω and T₀ are not reliably determined (the period may still be good).",
    "Nejistá perioda sama o sobě nevyvrací společnou modulaci.": "An uncertain period alone does not rule out a common modulation.",
    "harmonická (P/2)": "harmonic (P/2)", "roční alias": "yearly alias", "shoda nebo P/2": "agreement or P/2",
    "Perioda z periodogramu souhlasí s Keplerovým fitem (druhá metoda)": "Periodogram period agrees with the Keplerian fit (second method)",
    "P_LS = {} d ({}); módy {}/{}": "P_LS = {} d ({}); modes {}/{}",
    "P/2 je běžné u výstředných orbit (harmonická). Roční alias nebo neshoda = perioda nejistá.":
        "P/2 is common for eccentric orbits (harmonic). A yearly alias or a disagreement means an uncertain period.",
    "Orbitální frekvence nesplývá se spektrálním oknem vzorkování": "Orbital frequency does not coincide with the spectral window of the sampling",
    "Okno = periodogram samotných časů segmentů (1 = perioda vzorkování).": "Window = periodogram of the segment times alone (1 = sampling period).",
    # vynechání módu
    "zastaralé (jiné skupiny módů)": "outdated (different mode groups)", "zastaralé (jiný fit)": "outdated (different fit)",
    "zastaralé (starší výpočet trendů kadencí)": "outdated (older treatment of cadence trends)",
    "Starší verze spojovala kadence jednou přímkou, takže mohla hlásit rozpor neprávem. Spusť vynechání módu znovu.":
        "An older version joined the cadences by one line, so it could report a conflict wrongly. Run the leave-one-mode-out check again.",
    "zastaralé (jiné závislé módy)": "outdated (different dependent modes)",
    "Změnily se vyřazené násobky a kombinace. Spusť kontrolu vynechání módu znovu.":
        "The removed harmonics and combinations have changed. Run the leave-one-mode-out check again.",
    "málo měření ({}) pro {} posunů a trendů a škálu": "too few measurements ({}) for {} zero points and trends and the scale",
    "škálu nelze oddělit od posunů a trendů sérií": "the scale cannot be separated from the zero points and trends of the series",
    "Skupiny pulsací se změnily. Spusť kontrolu vynechání módu znovu.": "The pulsation groups have changed. Run the leave-one-mode-out check again.",
    "nestabilní parametry": "unstable parameters", "předpověď potvrzena": "prediction confirmed", "předpověď nepotvrzena": "prediction not confirmed",
    "neinformativní (slabá série)": "uninformative (weak series)", "nelze vyhodnotit (méně než dvě nezávislé pulsace)": "cannot be evaluated (fewer than two independent pulsations)",
    "nelze vyhodnotit": "cannot be evaluated", "úplný fit": "full fit", "— (všechny módy)": "— (all modes)", "předpověď: ": "prediction: ",
    "roční alias +": "yearly alias +", "roční alias −": "yearly alias −",
    "Podmíněná diagnostika: zanedbána korelace vynechané série se zbývajícími módy v témže segmentu; nejistoty lokální, bez aliasové nejednoznačnosti.":
        "Conditional diagnostic: the correlation of the omitted series with the remaining modes in the same segment is neglected; errors are local, without alias ambiguity.",
    "Soubory podkladů byly od fitu znovu zapsány; měření ověřena shodou χ² s uloženými parametry.":
        "The input files were rewritten after the fit; the measurements were verified by matching χ² with the saved parameters.",
    "Neplatný výsledek kontroly vynechání módu.": "Invalid result of the leave-one-mode-out check.",
    "Kontrola vynechání módu byla spočtena pro jiný fit.": "The leave-one-mode-out check was computed for a different fit.",
    # podmínky
    "ΔBIC s přeškálovanými chybami = Δχ²/max(1, χ²_red) − 5 ln N": "ΔBIC with rescaled errors = Δχ²/max(1, χ²_red) − 5 ln N",
    "max(1, χ²_red) = {}; surové ΔBIC = {}": "max(1, χ²_red) = {}; raw ΔBIC = {}",
    "S přeškálovanými chybami (χ²_red = {}): ": "With rescaled errors (χ²_red = {}): ",
    "(třída {})": "(class {})", "Nezávislé podporující módy": "Independent supporting modes",
    "Chybí frekvence některých módů: nezávislost odhadnuta konzervativně podle názvu módu.":
        "Frequencies of some modes are missing: independence estimated conservatively from the mode name.",
    "Bez zásadního rozporu módů (protifáze, odlišná amplituda zpoždění)": "No major conflict between modes (antiphase, different delay amplitude)",
    "žádný významný nesouhlasný mód": "no significant disagreeing mode",
    "Dvě konzistentní skupiny v protifázi: možný systém se dvěma pulsujícími složkami (PB2) – k prověření.":
        "Two consistent groups in antiphase: possible system with two pulsating components (PB2) – to be checked.",
    "σₛ každého módu × √max(1, χ²_red módu).": "σₛ of each mode × √max(1, χ²_red of the mode).",
    "Stabilní predikce při vynechání módu": "Stable prediction when a mode is left out",
    "Volitelná kontrola; spouští se zvlášť.": "Optional check; run separately.",
    "Prověřená rezidua (celkové i po módech χ²_red)": "Residuals checked (total and per-mode χ²_red)", "; vysoká: ": "; high: ",
    "Vysoké χ² samo binaritu nevylučuje (hlučný mód, podhodnocené chyby).": "A high χ² alone does not exclude binarity (noisy mode, underestimated errors).",
    "Hodnoceno vždy ze surových chyb: přeškálování nadbytek reziduí jen zohlední, nevysvětlí.":
        "Always evaluated from the raw errors: rescaling accounts for the excess residuals but does not explain them.",
    "Prověřené zázněje (blízké píky u podporujících módů)": "Beating checked (close peaks of the supporting modes)",
    "žádný pík pod 1/T segmentu": "no peak below the segment 1/T",
    "Chybí reference.json nebo délka segmentů (nepřipojený disk?).": "reference.json or the segment length is missing (disk not connected?).",
    "Bez nesouhlasu ruční kontroly (revize PM, hodnocení fitu)": "No disagreement from the manual inspection (PM review, fit rating)",
    "Ruční revize PM: bez změny (B).": "Manual PM review: no change (B).", "Fit ručně ohodnocen jako špatný.": "The fit was manually rated as bad.",
    "Orbita vysvětlí zpoždění lépe než přímka i společný polynom (ΔBIC Kepler − nejlepší z nich)":
        "The orbit explains the delays better than a line and a common polynomial (ΔBIC Kepler − best of them)",
    "Nejlepší hladký model: ": "Best smooth model: ", "; nejlepší polynom proti přímce (H0) ΔBIC = ": "; best polynomial vs line (H0) ΔBIC = ",
    "Porovnání modelů se spouští zvlášť.": "The model comparison is run separately.",
    "Když stejně dobře stačí hladká společná křivka, orbita není prokázaná (pomalá změna, perioda delší než data).":
        "If a smooth common curve does equally well, the orbit is not established (slow change, period longer than the data).",
    "Kalibrovaná FAP (bílý šum H0, informativní – třídu nemění)": "Calibrated FAP (H0 white noise, informative – does not change the class)",
    "< 0.001 (pracovní)": "< 0.001 (working value)",
    "Podmíněná na ručním výběru módů; korekce na vícenásobné testování v kalibrace_fap.csv.":
        "Conditional on the manual mode selection; multiple-testing correction in kalibrace_fap.csv.",
    "Volitelná Monte Carlo kalibrace se spouští zvlášť.": "The optional Monte Carlo calibration is run separately.",
    # důvody
    "Splněny všechny podmínky třídy A.": "All class A conditions are met.",
    "Splněny podmínky třídy B; pro A zbývá: ": "Class B conditions are met; missing for class A: ",
    "Hledání provedeno, ΔBIC": "Search performed, ΔBIC", "a žádný podporující mód.": "and no supporting mode.",
    "Nejednoznačné: nesplněno ": "Ambiguous: not met: ",
    "Hladký model (": "A smooth model (",
    ") vysvětlí zpoždění stejně dobře jako orbita: pomalá společná změna všech módů (možná dlouhoperiodická dvojhvězda, perioda delší než data); orbita neprokázána.":
        ") explains the delays as well as the orbit: slow common change of all modes (possibly a long-period binary, period longer than the data); orbit not established.",
    "Neúplný nebo nečitelný výstup fitu ": "Incomplete or unreadable fit output ",
    "Společný polynom vysvětlí zpoždění stejně dobře jako orbita: kandidát na dlouhoperiodickou dvojhvězdu (pomalá společná změna).":
        "A common polynomial explains the delays as well as the orbit: long-period binary candidate (slow common change).",
    "Porovnání modelů je spočtené pro jiný fit – spusť ho znovu.": "The model comparison was computed for a different fit – run it again.",
    "Hvězda má {} aktuální fity; použit {} (pravidlo: ručně dobrý, víc kadencí, vyšší ΔBIC).":
        "The star has {} current fits; used {} (rule: manually rated good, more cadences, higher ΔBIC).",
    "Uložené ΔBIC ve fitu nesouhlasí s přepočtem; použit přepočet Δχ² − (k₁−k₀) ln N.":
        "The ΔBIC stored in the fit disagrees with the recomputed value; the recomputed Δχ² − (k₁−k₀) ln N is used.",
    "Orbity hvězdy jsou na nepřipojeném disku – nelze vyhodnotit.": "The orbits of this star are on a disconnected disk – cannot be evaluated.",
    "Uložený fit nelze přečíst. Zkontroluj soubory a připojení disku.": "The saved fit cannot be read. Check the files and the disk connection.",
    "Fit nemá dost použitelných měření: ": "The fit does not have enough usable measurements: ",
    "Hvězda nemá data.": "The star has no data.", "Hvězda zatím nemá analýzu.": "The star has not been analysed yet.",
    "Nejvýše {} PM segmentů na mód (< {}): binaritu nelze smysluplně testovat.": "At most {} PM segments per mode (< {}): binarity cannot be tested meaningfully.",
    "Doložená negativní ruční revize PM grafů (B – bez změny), metoda: vizuální revize zpoždění v TauFitu. Orbitální hledání neproběhlo.":
        "Documented negative manual review of the PM plots (B – no change), method: visual inspection of the delays in TauFit. No orbital search was performed.",
    "Fit se nepodařil: ": "The fit failed: ", "Kandidát (K) bez orbitálního fitu – čeká na fit.": "Candidate (K) without an orbital fit – waiting for the fit.",
    "Bez orbitálního fitu a bez ručního rozhodnutí.": "No orbital fit and no manual decision.",
    "Třída B podle ručního hodnocení fitu Dobrý; návrh aplikace je {}.": "Class B from the manual fit rating good; the application proposal is {}.",
    "Ruční verdikt patří k jinému fitu. Zkontroluj ho před použitím výsledků.": "The manual verdict belongs to a different fit. Check it before using the results.",
    "Ruční verdikt {} se liší od návrhu {} (platí ruční).": "The manual verdict {} differs from the proposal {} (the manual one applies).",
    "bezrozměrné (1 = stejné zpoždění v sekundách jako společná orbita)": "dimensionless (1 = same delay in seconds as the common orbit)",
    # poznámky fitteru přebírané do varování
    "Některé segmenty přesahují 10 % orbity": "Some segments exceed 10 % of the orbit",
    "Perioda u hranice prohledávaného intervalu": "Period at the edge of the searched interval", "Excentricita blízko horní meze": "Eccentricity near the upper bound",
    "Degenerovaný fit": "Degenerate fit", "Špatně podmíněný Jacobian": "Ill-conditioned Jacobian", "Excentricita slučitelná s nulou": "Eccentricity consistent with zero",
    "Mód {} má méně než {} segmentů.": "Mode {} has fewer than {} segments.", "Pouze {} různých segmentů, potřebuji {}.": "Only {} distinct segments, {} needed.",
    "Nedostatek konečných měření, nulový rozsah času nebo nekladné sigma.": "Not enough finite measurements, zero time span or non-positive sigma.",
    "Po kontrole kvality nezůstala použitelná PM měření.": "No usable PM measurements left after the quality checks.",
    "Po odstranění překryvů nezůstala použitelná data pro společný fit.": "No usable data left for the joint fit after removing overlaps.",
    "Málo měření pro počet parametrů orbity a nulových bodů.": "Too few measurements for the number of orbital parameters and zero points.",
    "Žádný orbitální fit nekonvergoval; zkontroluj data, periody a max-nfev.": "No orbital fit converged; check the data, periods and max-nfev.",
    "Mód {}: podezření na skok zabalené fáze. Vyřeš počty cyklů nebo zvol jiné --modes.": "Mode {}: suspected jump of the wrapped phase. Resolve the cycle counts or choose other --modes.",
    "Neplatná struktura fit_result.json.": "Invalid structure of fit_result.json.",
    "Souhrn odkazuje na výsledek, který v této složce chybí.": "The summary refers to a result that is missing in this folder.", "Nespecifikovaná chyba": "Unspecified error",
    "Sigma a kovariance jsou podmíněné na referenci; společná mezisegmentová kovariance reference není zahrnuta.": "Sigma and covariance are conditional on the reference; the common inter-segment covariance of the reference is not included.",
    "Fáze nebyly rozbaleny. Počty cyklů přes dlouhé mezery nejsou určeny tímto fitem.": "Phases were not unwrapped. Cycle counts across long gaps are not determined by this fit.",
    "Referenční pulsace stále vyžadují kontrolu.": "The reference pulsations still need to be checked.",
    "Hlavní běh má needs_attention; zkontroluj podrobný stav a chyby běhu LS.": "The main run has needs_attention; check the detailed state and errors of the LS run.",
    "Výslovná aproximace: mezimódové kovariance byly zanedbány.": "Explicit approximation: inter-mode covariances were neglected.",
    "Orbita vyhodnocena v t_mid; potlačení amplitudy přes PM segment není korigováno.": "Orbit evaluated at t_mid; the amplitude suppression over the PM segment is not corrected.",
    "PM okno aproximováno rovnoměrným průměrem přes skutečný rozsah každého segmentu; není to přesná odezva fázového fitu.": "PM window approximated by a uniform average over the actual extent of each segment; this is not the exact response of the phase fit.",
    "Společná orbita předpokládá, že všechny použité pulsace patří téže složce dvojhvězdy.": "The common orbit assumes that all pulsations used belong to the same component of the binary.",
    "Každá série kadence:mód má vlastní nulový bod a případně trend; stejné F v různých kadencích není identifikace stejné pulsace.": "Each cadence:mode series has its own zero point and, if used, trend; the same F in different cadences does not identify the same pulsation.",
    "Mezikadencová kovariance není modelována. Do likelihood vstupují jen nepřekrývající se PM intervaly; referenční řešení jsou podmíněná stejně jako u jednotlivých fitů.": "The inter-cadence covariance is not modelled. Only non-overlapping PM intervals enter the likelihood; the reference solutions are conditional as in the individual fits.",
    "Překryvy: předem daná priorita kratší kadence. Vyřazují se celé PM segmenty; jejich hranice se nezkracují. Viz kontrola_kadenci.csv a vyrazena_pm.csv.": "Overlaps: the shorter cadence has a predefined priority. Whole PM segments are rejected; their boundaries are not shortened. See kontrola_kadenci.csv and vyrazena_pm.csv.",
    "Po kontrole překryvů přispívá pouze jedna kadence. Tento běh nepřidává nezávislá měření z ostatních kadencí.": "After the overlap check only one cadence contributes. This run does not add independent measurements from the other cadences.",
    "Kadence {}: žádná použitá měření po kontrole překryvů a počtu segmentů.": "Cadence {}: no measurements used after the checks of overlaps and segment counts.",
    "Obecný CSV/TXT vstup: nezávislé zadané směrodatné chyby, bez automatické filtrace kvality a bez unwrappingu.": "Generic CSV/TXT input: independent given standard errors, no automatic quality filtering and no unwrapping.",
    "Syntetická data: známé korelace, tři módy, nepravidelné segmenty.": "Synthetic data: known correlations, three modes, irregular segments.",
    "Degenerovaný fit: lokální kovarianční chyby nejsou k dispozici.": "Degenerate fit: local covariance errors are not available.",
    "Špatně podmíněný Jacobian; silné degenerace parametrů.": "Ill-conditioned Jacobian; strong parameter degeneracies.",
    "Excentricita slučitelná s nulou; omega a T0 nejsou spolehlivě určeny.": "Eccentricity consistent with zero; omega and T0 are not reliably determined.",
    "Excentricita blízko horní meze; ověř meze a profil likelihood.": "Eccentricity near the upper bound; check the bounds and the likelihood profile.",
    "Perioda u hranice prohledávaného intervalu.": "Period at the edge of the searched interval.",
    "Pozorováno méně než dvě orbity; možná degenerace s trendem.": "Fewer than two orbits observed; possible degeneracy with the trend.",
    "Velká mezera v orbitální fázi; e a orientace mohou být špatně určeny.": "Large gap in orbital phase; e and the orientation may be poorly determined.",
    "Redukované chi2 > 2; zkontroluj pulsace, chyby a korelace. Sigma nebyla automaticky zvětšena.": "Reduced chi2 > 2; check the pulsations, errors and correlations. Sigma was not increased automatically.",
    "Konkurenční perioda s delta chi2 < 9; lokální chyba nezahrnuje aliasovou nejednoznačnost.": "Competing period with delta chi2 < 9; the local error does not include the alias ambiguity.",
    "Pouze jeden pulsující mód; chybí nezávislá kontrola společného PM průběhu.": "Only one pulsation mode; there is no independent check of the common PM signal.",
    "Některé segmenty přesahují 10 % orbity; ověř aproximaci PM okna kratšími segmenty.": "Some segments exceed 10 % of the orbit; verify the PM window approximation with shorter segments.",
    "Delta BIC ani LS power nejsou kalibrovaný test binarity; nulová hypotéza má neidentifikované orbitální parametry.": "Neither delta BIC nor LS power is a calibrated binarity test; the orbital parameters are unidentified under the null hypothesis.",
    "Nesouhlas amplitudy/znaménka společného PM: ": "Amplitude/sign disagreement of the common PM: ",
    "; viz mode_checks ve fit_result.json. Prověř intrinsickou proměnnost nebo dvě pulsující složky.": "; see mode_checks in fit_result.json. Check for intrinsic variability or two pulsating components.",
    "; viz kontrola_modu.csv. Prověř intrinsickou proměnnost nebo dvě pulsující složky.": "; see kontrola_modu.csv. Check for intrinsic variability or two pulsating components.",
    "Nadměrná rezidua při fixní společné orbitě (pracovní mez chi2/dof > 2): ": "Excess residuals with the common orbit fixed (working limit chi2/dof > 2): ",
    ". Shoda amplitudy sama neznamená přijatelný fit; prověř model, chyby a pulsace.": ". Amplitude agreement alone does not mean an acceptable fit; check the model, errors and pulsations.",
    "Některé diagnostiky pulsací jsou degenerované; viz mode_checks ve fit_result.json.": "Some pulsation diagnostics are degenerate; see mode_checks in fit_result.json.",
    "Některé diagnostiky pulsací jsou degenerované; viz kontrola_modu.csv.": "Some pulsation diagnostics are degenerate; see kontrola_modu.csv.",
    "Kontrolní fit v t_mid; syntetická měření byla generována s konečnou délkou PM segmentu.": "Control fit at t_mid; the synthetic measurements were generated with a finite PM segment length.",
    "Lineární trendy byly výslovně fixovány na nulu.": "Linear trends were explicitly fixed to zero.",
    # revize
    "kandidát": "candidate", "bez změny": "no change", "chybí ": "missing ",
    # modely
    "jen posun každé série (H0 fitu)": "offset per series only (H0 of the fit)", "jen posun každé série": "offset per series only",
    "posun + trend každé série (H0 fitu)": "offset + trend per series (H0 of the fit)", "posun každé série + společná přímka": "offset per series + common line",
    "přímka + společný polynom stupně {}": "line + common polynomial of degree {}", "H0 + Keplerova orbita (uložený fit)": "H0 + Keplerian orbit (saved fit)",
    "polynom {}": "polynomial {}", "rezidua: χ²_red = {} > {}": "residuals: χ²_red = {} > {}",
    # kalibrace
    "H0 + gaussovský šum se skutečnými kovariancemi segmentů": "H0 + Gaussian noise with the real segment covariances",
    "H0 + bílý šum + korelovaný šum (série i společná složka módů)": "H0 + white noise + correlated noise (per series and common to the modes)",
    "syntetická fotometrie: nerozlišené blízké módy (zázněje), bez orbity": "synthetic photometry: unresolved close modes (beating), no orbit",
    "syntetická fotometrie: vlastní změny fáze a amplitudy pulsací, bez orbity": "synthetic photometry: intrinsic phase and amplitude changes, no orbit",
    "vložené známé orbity do H0 se šumem: úspěšnost detekce a určení periody": "known orbits injected into H0 with noise: detection and period recovery rate",
    "FAP je podmíněná na ručním výběru módů (nereprodukuje se) a na nastavení hledání shodném s fitem.":
        "The FAP is conditional on the manual mode selection (not reproduced) and on the same search settings as the fit.",
    # statistika
    "nevyhodnoceno (méně než {} segmentů)": "not evaluated (fewer than {} segments)", "frekvence nevyhodnocena (chybí TRACK)": "frequency not evaluated (TRACK missing)",
    "frekvence nevyhodnocena (méně než {} segmentů TRACK)": "frequency not evaluated (fewer than {} TRACK segments)",
    "formální chyba; χ²_red > 1 znamená, že přímka změny nepopisuje – nepřisuzovat hvězdnému vývoji":
        "formal error; χ²_red > 1 means that a line does not describe the changes – do not attribute to stellar evolution",
    "nevyhodnoceno (potřeba ≥ {} segmentů a ≥ {} d)": "not evaluated (needs ≥ {} segments and ≥ {} d)", "závisí na jednom segmentu": "depends on a single segment",
    "bez analýzy PM": "no PM analysis", "bez změny A (f nevyhodnoceno)": "no change of A (f not evaluated)", "bez změny A": "no change of A", "změna A": "change of A",
    "nejvíc segmentů, při shodě kratší kadence; ostatní jen kontrola rozporů": "most segments, shorter cadence if tied; other cadences only checked for conflicts",
    "hlavní (D)": "main (D)", "citlivost (D + C)": "sensitivity (D + C)", "vše – před vyloučením kandidátů": "all – before excluding candidates",
    "čtyřcestně (A i f vyhodnoceno): ": "four-way (A and f evaluated): ", "dominantni: ": "dominant mode: ",
    "|ΔA|/medián(A)": "|ΔA|/median(A)", "1–2 roky": "1–2 yr", "2–4 roky": "2–4 yr", "nad 4 roky": "> 4 yr",
}

# Popisy proměnnosti: výstup je anglicky, aplikace je ukazuje česky (cesky()).
VARIABILITY = {
    "málo dat": "too few data", "společné zpoždění módů (dvojhvězda?)": "common delay of modes (binary?)",
    "společná změna amplitudy (přístroj/kontaminace?)": "common amplitude change (instrument/contamination?)",
    "zázněj (blízký mód ve vzdálenosti {} d⁻¹, perioda zázněje {} d)": "beating (close mode at a separation of {} d⁻¹, beat period {} d)",
    "zázněj (blízký mód)": "beating (close mode)",
    "periodická modulace amplitudy (P≈{} d, symetrické postranní píky)": "periodic amplitude modulation (P≈{} d, symmetric side peaks)",
    "periodická modulace amplitudy (P≈{} d, bez jasného postranního píku)": "periodic amplitude modulation (P≈{} d, no clear side peak)",
    "periodická změna fáze jen tohoto módu (P≈{} d)": "periodic phase change of this mode only (P≈{} d)",
    "trend amplitudy ({} %/rok)": "amplitude trend ({} %/yr)", "nepravidelná změna amplitudy": "irregular amplitude change",
    "nepravidelná změna fáze": "irregular phase change", "stabilní": "stable",
}

# Názvy sloupců exportovaných tabulek.
HEADERS = {
    "navrh_tridy": "proposed_class", "navrh_popis": "proposed_class_text", "konecna_trida": "final_class", "zdroj_verdiktu": "class_source",
    "rucni_duvod": "manual_reason", "rucni_metoda": "manual_method", "rucni_zmeneno": "manual_changed", "kvalita_orbity": "orbit_quality",
    "zduvodneni": "reasoning", "delta_BIC_ulozene": "delta_BIC_stored", "rezim_chyb": "error_mode", "chi2_red_faktor": "chi2_red_factor",
    "delta_BIC_preskalovane": "delta_BIC_rescaled", "delta_AIC_preskalovane": "delta_AIC_rescaled", "x_snr_preskalovane": "x_snr_rescaled",
    "navrh_surove_chyby": "proposal_raw_errors", "navrh_preskalovane_chyby": "proposal_rescaled_errors", "kovariance": "covariance",
    "alternativni_periody": "alternative_periods", "podporujici_mody": "supporting_modes", "nezavisle_podporujici_mody": "independent_supporting_modes",
    "pb2_k_provereni": "pb2_to_check", "podminky_nesplnene": "conditions_not_met", "podminky_nevyhodnocene": "conditions_not_evaluated",
    "FAP_bily": "FAP_white", "B_bily": "B_white", "q_BH_bily": "q_BH_white", "FAP_korelovany": "FAP_correlated", "FAP_zazneje": "FAP_beating",
    "FAP_vlastni": "FAP_intrinsic", "varovani": "warnings", "revize_PM": "PM_review", "revize_mody": "PM_review_modes", "hodnoceni_fitu": "fit_rating",
    "fit_klic": "fit_key", "fit_vytvoren": "fit_created", "fit_verze": "fit_version", "fit_druh": "fit_kind", "kadence_fitu": "fit_cadences",
    "dalsi_aktualni_fity": "other_current_fits", "verze_pravidel": "rules_version", "faktor_sigma": "sigma_factor",
    "sigma_P_d_preskalovane": "sigma_P_d_rescaled", "sigma_x_s_preskalovane": "sigma_x_s_rescaled", "sigma_e_preskalovane": "sigma_e_rescaled",
    "sigma_omega_rad_preskalovane": "sigma_omega_rad_rescaled", "sigma_T0_d_preskalovane": "sigma_T0_d_rescaled",
    "sigma_f_M_Msun_preskalovane": "sigma_f_M_Msun_rescaled", "delta_BIC_pouzite": "delta_BIC_used", "delta_AIC_pouzite": "delta_AIC_used",
    "x_snr_pouzite": "x_snr_used", "zmena_navrhu": "proposal_changes", "porovnani_modelu": "model_comparison", "nejlepsi_polynom": "best_smooth_model",
    "delta_BIC_orbita_vs_polynom": "delta_BIC_orbit_vs_smooth", "delta_BIC_polynom_vs_H0": "delta_BIC_polynomial_vs_H0",
    "dlouhoperiodicky_kandidat": "long_period_candidate", "vztah_LS_k_fitu": "LS_vs_fit", "mody_LS_shoda": "modes_LS_agree",
    "okno_na_orbitalni_frekvenci": "window_at_orbital_frequency", "perioda_blizko_roku": "period_near_year",
    "vynechana_pulsace": "omitted_pulsation", "serie": "series", "stav": "status", "delta_chi2_predpovedi": "delta_chi2_prediction",
    "kadence": "cadence", "mod": "mode", "frekvence_d_inv": "frequency_d_inv", "nezavisla_pulsace": "independent_pulsation", "n_segmentu": "n_segments",
    "odchylka_od_1_sigma": "deviation_from_1_sigma", "faktor_chyb": "error_factor", "sigma_s_pouzita": "sigma_s_used", "podporuje": "supports",
    "stav_fitteru": "fitter_status", "harmonicka_kombinace": "harmonic_combination", "blizky_pik": "close_peak",
    # nastaveni.json exportu
    "verze_kodu": "code_version", "pravidla": "rules", "vytvoreno": "created", "projekt": "project", "pocet_TIC": "n_TIC",
    "pocty_konecnych_trid": "final_class_counts", "pocty_navrhu": "proposal_counts", "pocty_navrhu_druhy_rezim": "proposal_counts_other_mode",
    "rezim": "mode", "pocty": "counts", "nepripojene_orbity": "offline_orbits", "vstupy": "inputs", "jednotky": "units", "frekvence": "frequency",
    # kalibrace
    "scenar": "scenario", "popis": "description", "neuspesne": "failed", "podil_r_B_CI95_dolni": "fraction_r_B_CI95_low", "podil_r_B_CI95_horni": "fraction_r_B_CI95_high",
    "FAP_horni_mez_95": "FAP_upper_95", "FAP_neuspesne_jako_prekroceni": "FAP_failed_as_exceeding", "mez_rozliseni": "resolution_limit",
    "rodina_testu": "test_family", "pracovni_prah": "working_threshold", "pod_prahem": "below_threshold", "seminko": "seed", "beh": "run", "podminena": "conditional_on",
    # citlivost
    "trida": "class", "segmentu": "n_segments", "modu": "n_modes", "zakladna_d": "baseline_d", "pokryti": "coverage", "sablona": "template", "sigma_tau_ef_s": "sigma_tau_eff_s",
    # statistika
    "zdroj_tridy": "class_source", "vzorek_hlavni": "sample_main", "vzorek_D_C": "sample_D_C", "primarni_kadence": "primary_cadence", "dalsi_kadence": "other_cadences",
    "pravidlo_kadenci": "cadence_rule", "n_mody": "n_modes", "n_mody_A_vyhodnoceno": "n_modes_A_evaluated", "n_mody_A_zmena": "n_modes_A_changing",
    "n_mody_f_vyhodnoceno": "n_modes_f_evaluated", "n_mody_f_zmena": "n_modes_f_changing", "dominantni_mod": "dominant_mode", "dominantni_f": "dominant_f",
    "dominantni_SN": "dominant_SN", "dominantni_R_A_pct": "dominant_R_A_pct", "dominantni_q_A": "dominant_q_A", "dominantni_R_f": "dominant_R_f",
    "dominantni_q_f": "dominant_q_f", "kategorie_dominantni": "category_dominant", "kategorie_libovolny_mod": "category_any_mode",
    "rozpory_kadenci": "cadence_conflicts", "vzorek": "sample", "velicina": "quantity", "n_TIC": "n_TIC", "n_modu": "n_modes",
    "CI95_dolni": "CI95_low", "CI95_horni": "CI95_high", "sum_median": "noise_median",
}
RAW = {"rucni_duvod"}                 # text, který napsal uživatel, se nepřekládá


def _pattern(template):
    parts = [re.escape(x) for x in template.split("{}")]
    body = "(.{1,300}?)".join(parts)
    left = r"(?<!\w)" if template[0].isalnum() else ""
    right = r"(?!\w)" if template[-1].isalnum() else ""
    return re.compile(left + body + right)


def _table(pairs):
    return [(_pattern(a), b) for a, b in sorted(pairs, key=lambda x: -len(x[0].replace("{}", "")))]


@lru_cache(maxsize=1)
def _forward():
    return _table({**{k: v for k, v in EXACT.items() if k not in ONLY_WHOLE}, **TEXTS, **VARIABILITY}.items())


@lru_cache(maxsize=1)
def _backward():
    return _table((b, a) for a, b in VARIABILITY.items())


HELD = re.compile("([\ue000-\uf8ff])")       # zástupný znak za hotový kus (pořadí v seznamu kept)


def _apply(text, table, inner):
    kept = []
    if HELD.search(text):
        return text

    def replace(target):
        def run(match):
            out = target
            for group in match.groups():         # skupina může obsahovat už hotové kusy: ty nechat, přeložit jen zbytek
                out = out.replace("{}", "".join(x if HELD.fullmatch(x) else inner(x) if x else "" for x in HELD.split(group)), 1)
            kept.append(out)
            return chr(0xE000 + len(kept) - 1)       # hotový kus se už znovu nepřekládá
        return run
    for pattern, target in table:
        text = pattern.sub(replace(target), text)
    while kept and HELD.search(text):
        text = HELD.sub(lambda m: kept[ord(m[0]) - 0xE000], text)
    return text


@lru_cache(maxsize=8192)
def _translate(text):
    stripped = text.strip()
    if stripped in EXACT:
        return text.replace(stripped, EXACT[stripped])
    out = _apply(text, _forward(), _translate)
    # zbylá samostatná slova ve složených hodnotách: „F1 (slabý signál)“, „podmínka [ne vs ne na mezi]“
    return re.sub(r"(?<=\[)(\w+)(?= vs )|(?<= vs )([^\[\]]+)(?=\])|(?<=: )(\w+)(?=$|;)|(?<=\()(\w+)(?=\))",
                  lambda m: EXACT.get(m[0], m[0]), out)


def translate(value):
    return _translate(value) if isinstance(value, str) and value else value


def cesky(text):
    """Anglický popis proměnnosti → česky pro zobrazení v aplikaci; starý český popis nechá být."""
    return _apply(text, _backward(), str) if text else text


def tree(value):
    """Slovník/seznam pro JSON: přeložené klíče i texty."""
    if isinstance(value, dict):
        return {HEADERS.get(k, translate(k)) if isinstance(k, str) else k: tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [tree(v) for v in value]
    return translate(value)


def export_rows(rows, fields=None):
    fields = list(fields) if fields else list(dict.fromkeys(k for r in rows for k in r))
    names = [HEADERS.get(k, k) for k in fields]
    if len(set(names)) != len(names):
        raise ValueError("Dva sloupce mají stejný anglický název: " + ", ".join(sorted({n for n in names if names.count(n) > 1})))
    return [{HEADERS.get(k, k): (r[k] if k in RAW else translate(r[k])) for k in fields if k in r} for r in rows], names


def export_csv(path, rows, fields=None):
    import knihovna
    out, names = export_rows(rows, fields)
    knihovna.write_csv(path, out, names)


def read_export(path, keys):
    """keys: české názvy sloupců, které volající čeká. Hodnoty (kromě scénáře) zůstanou, jak jsou v souboru."""
    import knihovna
    back = {HEADERS[k]: k for k in keys if k in HEADERS}
    values = {v: k for k, v in EXACT.items() if k in ("bily", "korelovany", "zazneje", "vlastni", "citlivost")}
    rows = []
    for r in knihovna.read_csv(path):
        row = {back.get(k, k): v for k, v in r.items()}
        if "scenar" in row:
            row["scenar"] = values.get(row["scenar"], row["scenar"])
        rows.append(row)
    return rows

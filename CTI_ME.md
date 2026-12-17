# TauFit

Místní aplikace pro δ Scuti: TIC/KIC nebo seznam → TESS a Kepler → Lomb–Scargle / PM / FM / TRACK → ruční výběr → Keplerův fit → výsledky. Běží ve Windows, na Linuxu i macOS v prohlížeči a využívá dosavadní skripty a jejich uložené výstupy.

## Novinky

- **1.15.0 – přehlednější klasifikace a odolnější ukládání:**
  - *Klasifikace:* karty tříd fungují jako filtr, tlačítko **Změny návrhu** (hvězdy, kde rozhoduje režim chyb), **řazení** (χ²_red, ΔBIC, x/σx, perioda, TIC), stránkování po 150 hvězdách, zvýrazněný ΔBIC aktivního režimu, **Zpět na seznam**. Hromadné vynechání módu bere všechny návrhy B ve filtru (ze všech stránek).
  - *Nejistoty:* v detailu hvězdy vedle σ z fitu i **přeškálované σ** (P, x, e, ω, T₀, f(M)); v exportu `faktor_sigma`, `sigma_*_preskalovane`, hodnoty aktivního režimu `delta_BIC_pouzite`, `delta_AIC_pouzite`, `x_snr_pouzite` a `zmena_navrhu`. Původní sloupce se nemění.
  - *Fity:* do složky fitu se nově ukládá **`vyrazena_pm.csv`** (vyřazená měření PM s důvodem: překryv kadencí, pokrytí, slabá amplituda, fáze, málo segmentů; nevybrané módy jedním řádkem) a u společného fitu **`kontrola_kadenci.csv`** (kolik segmentů každé kadence se použilo). Fit si pamatuje délku nejdelšího segmentu, takže kontrola „segment ≤ x % periody“ funguje pro libovolný práh.
  - *Kontrola vynechání módu* se po změně prahů přepočítá z uložených předpovědí (bez nového fitu); po změně skupin pulsací je označená jako zastaralá.
  - *Ukládání:* tabulky a souhrny se zapisují přes dočasný soubor (výpadek nezanechá rozbitý soubor), každý export má vlastní složku, souběžné úpravy (jiná karta změnila pravidla, verdikt nebo výběr) aplikace ohlásí místo tichého přepsání. Klasifikace se obnoví i po změně ruční revize.
  - *Poškozené ruční záznamy* (verdikty, hodnocení, databáze revize): přehled se ukáže s varováním a vadné řádky přeskočí; **zápis, export a statistika se do opravy zastaví** a původní soubor zůstane beze změny.
  - *Monte Carlo:* kontrola parametrů (např. e < 1, neprázdná mřížka), pokračování odolné proti poškozenému souboru realizací, mez Δχ² pro citlivost jen z jediného kompatibilního běhu bílého šumu. **Odhad času pilotu** (Monte Carlo i obecná citlivost) teď správně počítá se souběžnými pracovníky.
  - *Hvězdy:* počet zaškrtnutých hvězd mimo filtr, **Odškrtnout vše**, **Zrušit filtry**; při odebírání upozornění na zaškrtnuté hvězdy mimo filtr.
  - *Grafy PM:* pás rozlišení 1/T ve třetím sloupci je o něco výraznější (u nově kreslených grafů).
- **1.14.0 – obecná citlivost metody:** ve Výsledcích → Klasifikace dvojhvězd rozbalovací část *Obecná citlivost metody*: simulace na umělých datech v bezrozměrných veličinách Q = x·√(N/2)/σ_τ a P/T, šablony pozorování ze vzorku, mapa úspěšnosti detekce a pro každou hvězdu limit **x₉₀** (nejmenší orbita, kterou by metoda u jejích dat našla v 90 % případů). Viz [Obecná citlivost metody](#obecná-citlivost-metody-volitelná).
- **1.13.0 – volitelné přeškálování chyb:** v klasifikaci přepínač *Chyby zpoždění*: **surové** (výchozí, beze změny proti dřívějšku) nebo **přeškálované podle χ²_red** (chyby se zvětší podle rozptylu reziduí, nikdy nezmenší; nic se nefituje znovu). Tabulka vždy ukazuje oba režimy (sloupce χ²_red, ΔBIC přešk., *Druhý režim*), filtr „návrh závisí na režimu chyb“ a export má oba návrhy. Viz [Přeškálování chyb](#přeškálování-chyb-volitelné). Dále v klasifikaci navíc **ΔAIC** a **ΔAICc** (informativně vedle ΔBIC, i absolutní BIC/AIC obou modelů); ruční revize v knihovně se vždy otevře pro celý projekt; na stránce Hvězdy je vidět uložený výběr hvězd a tlačítko **Zrušit výběr**; Parametry z katalogů v knihovně najdou podrobnosti fitů (chyby f(M), K₁, M₂,min).
- **1.12.0 – statistika vzorku:** karta Výsledky → *Statistika vzorku*: změny amplitud (PM) a frekvencí (TRACK) po módech a hvězdách, testy konstantnosti s Benjaminiho–Hochbergovou korekcí, časové škály s bootstrapem po hvězdách, vzorky D / D + C / vše, grafy a simulace záznějů. Viz [Statistika vzorku](#statistika-vzorku).
- **1.11.0 – Monte Carlo kalibrace:** v detailu hvězdy v klasifikaci volitelné simulace falešných detekcí (bílý a korelovaný šum, zázněje a vlastní změny pulsací v syntetické fotometrii) a citlivosti (vložené orbity); FAP = (r+1)/(B+1), pilotní odhad času, pokračování po přerušení. Viz [Klasifikace dvojhvězd](#klasifikace-dvojhvězd).
- **1.10.0 – klasifikace dvojhvězd:** na kartě Výsledky přehled *Klasifikace dvojhvězd* – třídy A–E podle pracovních prahů, oddělená kvalita orbity, porovnání H0/H1 (Δχ², ΔBIC), shoda módů, ruční verdikt, volitelná kontrola vynechání módu, export CSV. Viz [Klasifikace dvojhvězd](#klasifikace-dvojhvězd).
- **1.9.0 – hodnocení fitů:** na kartě Výsledky u každého fitu tlačítka **Dobrý / Ke kontrole / Špatný** (klávesy 1/2/3, 0 zruší), filtr podle hodnocení a souhrny podle hodnocení. Viz [Knihovna hvězd](#knihovna-hvězd-nové-projekty-od-verze-18).
- **1.8.9 – odolnost:** u každé hvězdy sloupec *Další krok* (co chybí, co je zastaralé), tlačítko **Dopočítat, co chybí** jen pro vybrané hvězdy a **Odebrat z projektu** / **Vrátit odebrané**. Platí pro nové projekty i pro importované (odkazem). Viz [Knihovna hvězd](#knihovna-hvězd-nové-projekty-od-verze-18).
- **1.8 – knihovna hvězd:** nové projekty mají všechno o každé hvězdě v jedné složce, hlavní stránka **Hvězdy** se seznamem a detailem hvězdy, import starších výsledků kopírováním a archiv místo přepisování. Viz [Knihovna hvězd](#knihovna-hvězd-nové-projekty-od-verze-18).
- **Windows bez instalace Pythonu:** instalátor `TauFit_Setup.exe` obsahuje Python i všechny knihovny. Instaluje se jen pro tvého uživatele (bez práv správce). Spouští se z nabídky Start; aplikace se otevře v prohlížeči a ukončí se tlačítkem **Ukončit** vlevo dole. Druhé spuštění jen znovu otevře okno.
- **Data kdekoli, i na externím disku:** při prvním spuštění vyber složku pro data a výsledky (např. `E:\TESS_data`). Výběr složky ukazuje připojené disky. Když je disk odpojený, aplikace to oznámí a nic nespustí. Ponechaná cache FITS je ve složce dat (`.fits_cache`), ne v domovské složce. Nastavení aplikace je v `%APPDATA%\TauFit` (Linux `~/.config/taufit`).
- **Kepler:** hvězdy zadávej jako `KIC 9651065` (převedou se na TIC přes katalog TIC na MAST). V kartě **Cíle a data** zvol družici TESS, Kepler nebo obojí. Kepler long cadence se ukládá do `TIC_…/1765s`, short cadence do `TIC_…/59s`, vedle TESS kadencí. Analýza, revize i společný fit tak fungují beze změny; společný fit Kepler + TESS má základnu ~10 let. Čas je stále BTJD = BJD_TDB − 2457000, pro Kepler tedy záporný.
- **Délka segmentů:** zvlášť pro TESS, Kepler long cadence a Kepler short cadence, nebo podle počtu bodů v segmentu (pro každou kadenci se převede na dny, aplikace ukáže výslednou délku). Změna délky nevyžaduje nové stažení – segmenty se jen znovu rozdělí z uložené stitched křivky. Výchozí TESS nastavení dává stejné segmenty jako dřív.
- **Nyquistova frekvence:** analýza zkontroluje každou referenční frekvenci proti všem jejím odrazům k·fs ± f až do zvolené meze (výchozí 100 d⁻¹) na celé křivce. Díky barycentrické korekci času je skutečný pík nejsilnější (Murphy, Shibahashi & Kurtz 2013). Režim *Kontrolovat* jen zapíše `nyquist.json`; režim *Kontrolovat a použít* nahradí jednoznačné aliasy skutečnou super-Nyquistovou frekvencí ještě před PM, takže časová zpoždění mají správné znaménko i velikost. U krátkých záznamů (typicky jeden sektor TESS) bývá výsledek „nejednoznačné“ – to je poctivé, ne chyba.

## Knihovna hvězd (nové projekty od verze 1.8)

Nový projekt je **knihovna hvězd**: všechno o jedné hvězdě je v její složce, takže není potřeba přemýšlet, který běh co vytvořil.

```
Diplomka/
├── hvezdy/
│   └── TIC_260353074/
│       ├── data/1765s, data/120s …       stažená a segmentovaná data
│       ├── analyza/1765s …               analýza pulsací (pm.csv, grafy, promennost.png)
│       ├── orbita/                       orbitální fit
│       └── archiv/2026-12-04_1530/       starší výsledky (nic se nemaže)
├── prehled/
│   ├── hvezdy.csv                        co je u které hvězdy hotové
│   ├── promennost/                       charakteristiky proměnnosti všech hvězd
│   ├── revize/                           ruční revize (rozhodnutí K/P/B pro celý projekt)
│   ├── revize_automaticka/               návrhy automatického třídění
│   ├── orbity/souhrn_orbit.csv           souhrn orbit všech hvězd
│   └── import_….txt                      protokol importu
└── .taufit/                              pracovní soubory aplikace (není třeba otevírat)
```

**Stránka Hvězdy** (výchozí v knihovně) ukazuje seznam hvězd a u každé, co má hotové: data, analýzu, proměnnost, revizi, orbitu a archiv. Zaškrtni hvězdy (nebo napiš nové TIC/KIC do pole) a zvol **Stáhnout**, **Analyzovat**, **Charakterizovat proměnnost** nebo **Udělat vše automaticky**. Kliknutím na hvězdu se otevře její detail: grafy analýzy pro každou kadenci, tabulka proměnnosti, orbita s grafem a seznam archivovaných výsledků.

- **Seznam hvězd se pamatuje** (i mezi spuštěními), takže se ukáže hned i u tisíců hvězd na externím disku; po každé dokončené úloze se přepočítá sám. Tlačítko **Obnovit** ho načte znovu z disku – např. po připojení disku, nebo když jsi soubory měnil mimo TauFit.
- **Výběr je jen filtr.** Výsledky se vždy ukládají ke hvězdě, ne do složky podle výběru. Nemusíš volit „aktuální výběr / projekt“.
- **Nový výpočet nic nepřepíše.** Když hvězdu analyzuješ znovu s jiným nastavením nebo s novými daty, předchozí výsledek se přesune do `archiv/<datum>/`. Se stejným nastavením se hotová práce jen převezme.
- **Import starších výsledků:** tlačítko **Importovat starší výsledky** na stránce Hvězdy. Vyber složku se starším projektem (např. JIH/SEVER na externím disku). TauFit ji prohledá a převezme stažená data, analýzy pulsací (`analyza_usporna`, `tess_ls_batch_run`, `vysledky_vyberu` …), ruční revizi (včetně rozhodnutí a poznámek, zůstanou platná) a orbitální fity, roztříděné podle hvězd. U více verzí téže analýzy vezme nejnovější. Hvězdy, které už v projektu jsou, se nepřepíšou, takže import lze bezpečně opakovat. Co se převzalo, je v `prehled/import_….txt`.
  - **Jen odkazem** (výchozí): nic se nekopíruje. Hvězda v projektu dostane jen malý soubor `odkaz.json` s cestou k původní složce a data se čtou přímo z ní (externí disk proto musí být při práci připojený, jinak je u hvězdy „⚠ disk nepřipojen“). Funguje na každém disku (i exFAT), na Ubuntu i ve Windows. Když je projekt na stejném disku jako starší výsledky, odkazy fungují i po připojení disku jinam (Ubuntu `/media/…` vs. Windows `E:\`). Do původní složky TauFit nikdy nezapisuje: nová analýza, fit nebo stažení hvězdy uloží výsledek do projektu a odkaz přesune do archivu hvězdy; graf proměnnosti se uloží do projektu.
  - **Zkopírovat:** projekt bude samostatný (originál pak můžeš smazat), ale zabere stejně místa jako původní složka.
- **Okolí frekvencí v grafech PM:** starší analýzy (staré jádro, nebo starší verze TauFitu) mají graf PM jen se dvěma sloupci (zpoždění a amplituda). Tlačítko **Grafy PM: doplnit okolí frekvencí** (stránka Hvězdy, řádek Starší grafy) (pro zaškrtnuté hvězdy, nebo celý projekt) dokreslí třetí sloupec – spektrum dat a reziduí v okolí každé frekvence – jen z hotových výsledků a dat, nic se nepřepočítává. Nový graf se uloží vedle jako `analyza/<kadence>/graphs/pm_okoli.png` v projektu; původní `pm_evolution.png` ani starší projekt se nemění, takže rozhodnutí v ruční revizi zůstanou platná. Detail hvězdy i ruční revize pak ukazují nový graf. Analýzy, které třetí sloupec už mají, se přeskočí.
- **Periodogram orbit ve frekvenci:** starší orbitální fity (původní fitter, nebo TauFit před verzí 1.3) mají v grafu orbity vpravo dole periodogram v periodách. Tlačítko **Grafy orbit: periodogram ve frekvenci** graf vykreslí znovu ze **stejného uloženého fitu** (žádné nové fitování): načte podklady fitu, ověří jejich otisk a že s uloženými parametry dávají stejné χ², a teprve pak kreslí – periodogram ve frekvenci, perioda na horní ose, ostatní panely beze změny. Nový graf se uloží do `orbita/prekresleno/…` v projektu a detail hvězdy i karta Výsledky ho ukazují místo původního; výsledky fitu ani původní graf se nemění. Když podklady fitu nejsou dostupné nebo se od fitování změnily, graf se nepřekreslí a TauFit to vypíše.
- **Orbity ze starších projektů:** má-li starý projekt složku `orbitalni_fity_spolecne` (vypracované společné fity; hvězdy s jedinou kadencí v ní mají samostatný fit), převezmou se orbity **jen z ní** a ostatní složky orbit (`orbitalni_fity`, `orbitalni_fity_po_revizi`, `…_rucni_kandidati` …) se vynechají – protokol importu je vyjmenuje. Jiné složky zvolíš v dialogu importu → **Složky orbit (pokročilé)**: názvy oddělené čárkou v pořadí priority, např. `orbitalni_fity_spolecne, orbitalni_fity_po_revizi` (u každé hvězdy se vezme první složka, ve které je). Opakovaný import téže složky orbity přepojí podle nové volby (hvězdám, které ve vybraných složkách nejsou, se orbita z této složky odebere); data, analýzy ani revize se nemění a hvězd s vlastními novými fity se to netýká. Projekt importovaný verzí 1.8.2 tak opravíš opakovaným importem.
- **Procházení výsledků:** na kartě **05 Výsledky** je nahoře volba **Všechny hvězdy** – orbity celého projektu v jedné galerii, šipkami ← → se listuje hvězdu po hvězdě, „Najít TIC“ a „Kadence“ filtrují. Jednotlivé hvězdy jsou v seznamu dál k dispozici.
- **Hodnocení fitů (ruční třídění):** na kartě **05 Výsledky** je u každého fitu řádek **Moje hodnocení: Dobrý / Ke kontrole / Špatný**. Rychleji to jde klávesami **1 / 2 / 3** (**0** hodnocení zruší) a šipkami ← →; se zaškrtnutým *pak další* se po ohodnocení rovnou ukáže další fit. K hodnocení můžeš připsat poznámku (uloží se Enterem). Filtr **Moje hodnocení** ukáže jen neohodnocené, dobré, ke kontrole nebo špatné fity a pod tlačítky je průběžný počet.
  - Hodnocení patří ke konkrétnímu fitu (složka `fit_<otisk>`); nový fit téže hvězdy je zase neohodnocený. Nic se nemaže ani nepřesouvá, hodnocení jde kdykoli změnit.
  - Ukládá se do `prehled/orbity/hodnoceni_fitu.csv` (tabulka pro LibreOffice: tic, kadence, fit, hodnocení, poznámka, kdy). Souhrn `prehled/orbity/souhrn_orbit.csv` má sloupec **hodnoceni** a vedle vzniknou výběry `souhrn_orbit_dobre.csv`, `souhrn_orbit_ke_kontrole.csv` a `souhrn_orbit_spatne.csv` – pro diplomku stačí vzít ten s dobrými.
  - Ve sloupci *Další krok* na stránce Hvězdy: *ohodnotit fit*, *fit ke kontrole*, *fit zamítnut* (všechny aktuální fity hvězdy jsou špatné), nebo *hotovo* (aspoň jeden dobrý). Hvězdu se zamítnutým fitem „Dopočítat, co chybí“ znovu nefituje – přefituj ji jinak (jiné módy v revizi, zaškrtnout ji a „Přefitovat i kandidáty, kteří už orbitu mají“), nebo ji v revizi označ B.
  - Mimo knihovnu (starší projekty JIH/SEVER) se hodnocení ukládá do nastavení aplikace, do složek projektu se nezapisuje.
- **Přidávání a odebírání kandidátů na dvojhvězdu:** rozhoduje se v **03 Ruční revizi** – **K** přidá kadenci mezi kandidáty (s výběrem módů), **B** hvězdu vyřadí, **P** = vrátit se později. Na stránce Hvězdy pak **Fitovat nové kandidáty** spustí orbitální fit jen kandidátů, kteří ještě orbitu nemají; vypracované (i importované společné) orbity zůstanou beze změny. Na kartě 04 je k tomu volba „Přefitovat i kandidáty, kteří už orbitu mají“. V knihovně je výchozí společný fit kadencí. Hvězda vyřazená v revizi (jen B, žádné K) se ve Výsledcích → Všechny hvězdy skryje (orbita zůstává na disku; označením K se vrátí). Seznam hvězd jde filtrovat: kandidáti, kandidáti bez orbity, s orbitou, bez rozhodnutí, ke kontrole, vyřazení.
- **Co u hvězdy zbývá – sloupec Další krok:** každá hvězda má řetězec kroků *data → analýza → proměnnost → ruční revize → orbita*. Sloupec ukazuje první krok, který chybí: *stáhnout data*, *analyzovat*, *posoudit v ruční revizi*, *orbitální fit*, *hotovo*, nebo *vyřazena v revizi*. Značka ⚠ (podrobnost po najetí myší) znamená, že se změnil dřívější krok a pozdější je **zastaralý**:
  - analýza je starší než nově stažená data;
  - rozhodnutí revize je starší než nová analýza (hvězdu je potřeba znovu posoudit);
  - orbita je spočtená ze starší analýzy;
  - proměnnost není spočítaná.
  Výsledky převzaté ze staršího projektu (import kopií i odkazem) se nemění, takže nezastarávají – dokud je v projektu nespočítáš znovu. V projektu bez ruční revize (automatický režim) platí automatické třídění, pokud proběhlo po analýze. Filtr nad seznamem: *Něco chybí nebo je zastaralé*, *Zastaralé*, *Čekají na ruční revizi*, *Čekají na orbitální fit*.
- **Dopočítat, co chybí:** pro zaškrtnuté hvězdy (nebo pro všechny) spustí jen kroky, které chybí nebo jsou zastaralé, a to ve správném pořadí: analýza (jen chybějící kadence; nastavení z karty Analýza pulsací) → proměnnost → grafy PM → orbitální fit kandidátů bez orbity nebo se zastaralou orbitou (nastavení z karty 04) → grafy orbit. Aktuální výsledky nechá být a do staršího projektu nikdy nezapisuje. Ruční revizi za tebe neudělá: na konci vypíše hvězdy, které na ni čekají. Volba *Hvězdy bez rozhodnutí roztřídit automaticky* místo toho použije automatické třídění (v projektu, který ruční revizi nikdy nepoužil, se použije samo). Pokaždé jde jen o vybrané hvězdy: tabulky v `prehled/` (proměnnost, souhrn orbit, seznam hvězd) si řádky ostatních hvězd ponechají.
- **Odebrat z projektu:** zaškrtnuté hvězdy se přesunou do `odebrane/<datum>/` v projektu (nic se nemaže) a zmizí ze seznamu, souhrnů, Výsledků i z výběru (takže je „Stáhnout“ nepřidá zpátky). Tlačítko **Vrátit odebrané** je vrátí. Hvězdu přidáš napsáním TIC a **Stáhnout** (nebo rovnou **Dopočítat, co chybí** po stažení).
- **Přidávání nic nepokazí:** nové hvězdy se přidají vedle importovaných; další import (např. SEVER po JIHu) jen doplní hvězdy, které v projektu ještě nejsou; nový výpočet importované hvězdy se uloží do projektu a předchozí výsledek (i odkaz) se přesune do jejího archivu. Pozor jen na to, že ruční revize se při importu převezme jednou: rozhodnutí, která později uděláš ve starém projektu, se do knihovny samy nepřenesou (opakovaný import doplní rozhodnutí u hvězd, které v revizi knihovny ještě nejsou; rozhodnutí, která už v knihovně jsou, nepřepíše). Dál proto rozhoduj už jen v TauFitu.
- Ruční revize a orbitální fit fungují jako dřív (karty 03 a 04), jen bez voleb zdroje: revize je vždy `prehled/revize`, fit se uloží do `orbita/` každé hvězdy.

Starší projekty (JIH, SEVER a projekty založené před verzí 1.8) fungují dál v původním uspořádání popsaném níže. Do knihovny je převedeš tak, že založíš nový projekt a starý do něj importuješ.

## Klasifikace dvojhvězd

Karta **05 Výsledky → Klasifikace dvojhvězd** (jen knihovna hvězd). Vyhodnocuje **hotové** orbitální fity: nic nestahuje, nefituje ani nesimuluje a při otevření nic nezapisuje. Každá hvězda (TIC) je v přehledu jednou.

**Dvě oddělené otázky.** *Třída* říká, jak silné jsou důkazy pro společný orbitální signál; *kvalita orbity* říká, jak spolehlivě jsou určené parametry. Dokončený fit sám nic nepotvrzuje.

- **Porovnání modelů** (stejná měření, kovariance i trendy): H0 τⱼ = bⱼ + cⱼ(t − t_ref), H1 navíc společná orbita τ_orb(t). Zobrazí se χ² obou modelů, N, počty parametrů, stupně volnosti, χ²_red, Δχ² = χ²₀ − χ²₁ a ΔBIC = BIC₀ − BIC₁ = Δχ² − 5 ln N (přepočteno a porovnáno s hodnotou uloženou ve fitu – znaménko je ověřené). Kladné ΔBIC favorizuje orbitu; není to pravděpodobnost binarity a Δχ² nelze bez kalibrace testovat jako χ² s 5 stupni volnosti.
- **AIC pro srovnání:** ΔAIC = AIC₀ − AIC₁ = Δχ² − 10 a ΔAICc = s opravou na konečný počet měření, AICc = AIC + 2k(k + 1)/(N − k − 1). AIC penalizuje 5 parametrů orbity jen 10, BIC 5 ln N (≈ 23 při N = 100, ≈ 35 při N = 1000), takže BIC je pro rozhodnutí o detekci přísnější; třídy se řídí ΔBIC. Absolutní BIC a AIC v detailu jsou dány jen do konstanty společné oběma modelům – smysl mají rozdíly.
- **Přeškálování chyb (volitelné)** <a id="přeškálování-chyb-volitelné"></a>: formální chyby zpoždění předpokládají bílý šum, a když je χ²_red modelu s orbitou výrazně nad 1, jsou podhodnocené. Přepínač *Chyby zpoždění* (nebo zaškrtávátko v *Pracovních prazích*) zvolí, podle čeho se počítají třídy:
  - *surové* (výchozí): jako dřív;
  - *přeškálované podle χ²_red*: pro ΔBIC a ΔAIC se Δχ² nejprve dělí max(1, χ²_red) celé hvězdy a poté se odečte původní penalizace. Stejným faktorem se dělí Δχ² konkurenčních period (= práh škálovaný hvězdu po hvězdě: Δχ² > max(1, χ²_red)·(práh + 5 ln N)); x/σx s chybou × √max(1, χ²_red); ve shodě módů σₛ každého módu × √max(1, χ²_red módu) – to je pro tuto kontrolu přesné. Podmínka reziduí pro třídu A se hodnotí vždy ze surových chyb.
  - Měření ani orbita se nemění, nic se nefituje. Druhý režim je vždy vidět vedle (sloupec *Druhý režim*, v detailu hvězdy odstavec „Režim chyb“), takže hned vidíš, u kterých hvězd na volbě záleží (filtr *Varování → návrh závisí na režimu chyb*). Volba se ukládá s prahy (mění verzi pravidel), ruční verdikty zůstávají. Export: surové `delta_BIC`, `x_snr`, přeškálované `*_preskalovane`, `chi2_red_faktor`, `rezim_chyb` a návrhy `navrh_surove_chyby` / `navrh_preskalovane_chyby`; v kontrole módů `faktor_chyb` a `sigma_s_pouzita`.
- **Shoda módů:** škála sⱼ ± σₛ (kontrola při fixní orbitě, tj. podmíněná), χ²_red, stav. Podporující mód: |sⱼ − 1| ≤ 3σₛ a sⱼ/σₛ ≥ 3. Stejná frekvence v různých kadencích je *jedna* pulsace (sloupec „Pulsace“), harmonické a kombinační frekvence se nepočítají jako nezávislé. Varování: blízký pík pod 1/T segmentu (zázněje), slabý mód, příznaky reference, vysoká rezidua, protifáze (dvě skupiny → možný PB2).
- **Třídy (pracovní návrh, ne publikovaná kritéria, nekalibrováno):** A – ΔBIC > 10, x/σx ≥ 5, ≥ 2 nezávislé podporující módy, bez rozporu, stabilní vynechání módu, prověřená rezidua a zázněje; B – ΔBIC > 6, x/σx ≥ 3, ≥ 2 nezávislé podporující módy, bez rozporu; C – ostatní s fitem; D – hledání provedeno, ΔBIC ≤ 2 a žádný podporující mód, nebo doložená negativní ruční revize PM (s uvedením metody); E – nedostatek dat; *dosud nevyhodnoceno* – chybí fit, porovnání s H0 (starší fit bez diagnostik) nebo je disk odpojen. Chybějící fit **není** D. Nevyhodnotitelná podmínka se nepočítá jako splněná. U každé podmínky je naměřená hodnota, mez a výsledek (ano / ne / nevyhodnoceno).
- **Kvalita orbity:** dobře určená / nejednoznačná / nelze posoudit podle x/σx, základny/periody, největší mezery ve fázi (0,35), konkurenčních period (Δχ² < 9), P a e na mezích (při P_max = základna/2 je perioda na mezi vynucena nastavením), hodnosti kovariance, χ²_red > 2 a segmentů delších než 10 % P. U téměř kruhové orbity jsou ω a T₀ nejisté i při dobré periodě.
- **Ruční verdikt** (třída, důvod, metoda) má přednost před návrhem a uloží se zvlášť (`prehled/klasifikace/rucni_verdikty.csv`) i s časem, verzí pravidel, tehdejším návrhem a použitým fitem. Změna prahů ho nemění. Výběr K/P/B v ruční revizi PM zůstává samostatný (je jen vidět v přehledu); negativní revize (B) a fit ohodnocený jako špatný jsou „nesouhlas ruční kontroly“ a brání třídám A/B.
- **Pracovní prahy…** – všechny meze jdou změnit; uloží se do `prehled/klasifikace/pravidla.json` s verzí, návrhy se přepočítají.
- **Použitý fit:** má-li hvězda víc aktuálních fitů, použije se ručně ohodnocený jako dobrý, jinak ten s víc kadencemi, jinak s vyšším ΔBIC (uvedeno v detailu).
- **Kontrola vynechání módu** (volitelná, náročná – tlačítko v detailu hvězdy nebo „Vynechání módu pro zobrazené B“): podklady fitu se znovu načtou a ověří, pro každou nezávislou pulsaci se orbita **znovu najde** ze zbývajících módů (včetně hledání periody, harmonické se vyřadí) a předpoví se vynechaná série s vlastním posunem a trendem, s nejistotou orbity přičtenou ke kovarianci. Porovná se Δχ² předpovědi proti H0 vynechané série, škála s, rozdíl P a x proti úplnému fitu (v σ) a aliasy (2P, P/2, roční). Výsledek: stabilní / nestabilní / nelze vyhodnotit (méně než dvě nezávislé pulsace). Je to podmíněná diagnostika (korelace vynechané série se zbývajícími v témže segmentu se zanedbává). Uloží se do `prehled/klasifikace/vynechani_modu/TIC_….json` a platí jen pro fit, ke kterému byla spočtena.
- **Export CSV (nový běh):** `prehled/klasifikace/behy/<čas>_<pravidla>/` a kopie v `prehled/klasifikace/`: `klasifikace_dvojhvezd.csv` (jeden řádek na TIC), `kontrola_modu.csv` (série × mód), `nastaveni.json` (prahy, verze kódu, použité fity, jednotky) a `METODIKA.md` (stručný český popis metodiky pro diplomku). Jednotky: τ a x v s, P v d, T₀ v BTJD, ω v rad, f(M) v M☉, frekvence v d⁻¹, s bezrozměrné.

### Monte Carlo kalibrace (volitelná)

V detailu hvězdy v klasifikaci: **Monte Carlo kalibrace falešných detekcí a citlivosti**. Nic se nespouští samo.

- Podklady uloženého fitu se znovu načtou a ověří (skutečné časy, délky a mezery segmentů, chyby, mezimódové kovariance). Každá realizace projde **stejným hledáním** jako fit (rozsah period, LS píky a násobky, mřížka excentricit a počátečních řešení, počet startů); statistika je nejlepší Δχ² = χ²₀ − χ²₁ z celého hledání. Výběr módů je převzatý z fitu – ruční předvýběr se nereprodukuje, FAP je proto **podmíněná** na tomto výběru.
- **Scénáře** (co obsahují): *bílý šum* – H0 (posun a trend každé série ze skutečných dat) + gaussovský šum se skutečnými kovariancemi segmentů; *korelovaný šum* – navíc červený šum s exponenciálním jádrem pro každou sérii a společná složka všech módů (napodobí systematiku sektorů; amplituda standardně z nadbytku rozptylu reziduí fitu, časová škála 30 d – parametry modelu, ne odhad); *zázněje* – syntetická fotometrie ve skutečných segmentech: každá pulsace má nerozlišený blízký mód (δf mezi 1/základna a 1/(2·segment), poměr amplitud 0,05–0,3), fáze se měří lineárním fitem při pevných frekvencích jako v PM analýze, šum fotometrie je nastaven tak, aby chyba zpoždění odpovídala skutečné; *vlastní změny pulsací* – totéž s náhodnou procházkou fáze (0,0002 cyklu/√d) a pomalou modulací amplitudy (do 30 %, periody 50–500 d), nezávisle pro každou pulsaci. Žádný z FAP scénářů neobsahuje orbitu.
- **FAP = (r + 1)/(B + 1)**: B platných realizací, r z nich s Δχ² ≥ pozorované. Nikdy nulová; uvádí se r, B, neúspěšné realizace (hledání nekonvergovalo – nejsou v B), 95% Clopperův–Pearsonův interval podílu r/B, mez rozlišení 1/(B + 1) a konzervativní hodnota (r + f + 1)/(B + f + 1), jako by všechny neúspěšné překročily. Pracovní práh 0,001.
- **Vícenásobné testování:** `prehled/kalibrace/kalibrace_fap.csv` uvádí pro každý scénář rodinu testů = hvězdy s dokončenou kalibrací tohoto scénáře, Bonferroniho m·FAP a Benjaminiho–Hochbergovo q. Výsledky jednotlivých nebo nekorigovaných hvězd nejsou kalibrací celého vzorku.
- **Citlivost** (odděleně od falešných poplachů): do H0 se šumem (bílým nebo korelovaným) se vkládají známé orbity na mřížce P (logaritmicky v rozsahu hledání) × x (násobky mediánu σ zpoždění) × e, ω a T₀ náhodně. Úspěšnost detekce (ΔBIC nad prahem třídy B a, je-li k dispozici aspoň 999 realizací bílého šumu, Δχ² nad mezí pro FAP 0,001) a správné periody (±5 %) s 95% Wilsonovými intervaly, i s počtem orbit v časové základně.
- **Čas:** jedna realizace trvá zhruba jako jeden orbitální fit. **Pilot** spočítá 3 realizace a vypíše odhad celého běhu pro zvolený počet realizací a pracovníků (jader). Realizace se ukládají průběžně do `prehled/kalibrace/<scénář>/TIC_…/<běh>/realizace.csv`; po přerušení se stejným nastavením pokračuje. Stejné semínko dá stejné výsledky bez ohledu na počet pracovníků.
- FAP je v klasifikaci jen **informativní** podmínka (třídu nemění) a v exportu sloupce FAP_bily, B_bily, q_BH_bily, FAP_korelovany, FAP_zazneje, FAP_vlastni.

Ověřeno na syntetických datech (známá orbita ve třech módech, stabilní hvězda, modulace jediného módu, zázněj, protifáze, hlučný mód, případ „χ²_red 1,2, e na mezi, x = 143 ± 687 s, P na mezi, ΔBIC > 200“ – nikdy A) a na skutečném běhu pipeline se syntetickou hvězdou. Prahy nejsou kalibrované; kalibrace falešných detekcí (Monte Carlo) a statistika vzorku přijdou v dalších verzích.

### Obecná citlivost metody (volitelná)

Výsledky → Klasifikace dvojhvězd → rozbalit **Obecná citlivost metody – simulace na umělých datech**. Odpovídá na otázku, jak velkou orbitu metoda spolehlivě najde – obecně, ne jen u jedné hvězdy – a co tedy znamená třída D („bez orbity nad limitem“, ne „osamocená hvězda“).

- **Bezrozměrné veličiny:** citlivost závisí hlavně na síle signálu vůči šumu zpoždění a na periodě vůči délce pozorování. Simuluje se proto v **Q = x·√(N/2)/σ_τ** (x = a₁ sin i / c, N = počet měření zpoždění, σ_τ = medián chyby; u kruhové, dobře pokryté orbity je očekávané Δχ² ≈ Q²) a **P/T** (T = časová základna). Mřížka: Q = 2–16, P/T = 0,05–0,75, e = 0 a 0,5, 6 opakování v buňce.
- **Šablony pozorování ze vzorku:** nejdřív se (jen čtením) projdou PM výsledky všech hvězd: pro každou kadenci N, σ_τ, základna, délka segmentu, pokrytí základny daty a χ²_red modelu bez orbity – se stejným výběrem kvalitních módů jako fit bez revize (`vlastnosti_dat.csv`). Šablony mají medián základny, délky segmentu a počtu módů vzorku a pokrytí v kvartilech vzorku (souvislé pozorování, nebo bloky po ~3 sektorech TESS s mezerami).
- **Realizace:** umělé segmenty a módy, chyby s rozptylem a mezimódovou korelací 0,25, náhodné nulové body a trendy, gaussovský šum, vložená orbita (ω a T₀ náhodně) a **stejné hledání orbity jako fit** (výchozí nastavení). Detekce = ΔBIC nad prahem třídy B; zvlášť správná perioda (±5 %). Hledání, které nekonvergovalo, se počítá jako nenalezená orbita.
- **Výsledky** (`prehled/kalibrace/obecna/<běh>/`): `mapa_detekce.csv` a graf (úspěšnost s 95% Wilsonovými intervaly), `prahy_Q.csv` (Q₅₀ a Q₉₀ pro každou šablonu, P/T a e; „>“ = nedosaženo ani při největším Q, typicky P > T/2 mimo rozsah hledání), **`limity_hvezd.csv`** – pro každou hvězdu (nejcitlivější kadence) **x₉₀ = Q₉₀ · σ_τ,ef / √(N/2)** pro mřížku P/T a pro P = 50, 100, 200, 400 d, podle šablony s nejbližším pokrytím; `limity_hvezd_kadence.csv` pro všechny kadence. V režimu přeškálovaných chyb je σ_τ,ef = σ_τ·√max(1, χ²_red) (z fitu, jinak z modelu bez orbity). V aplikaci tabulka Q₉₀ a medián x₉₀ podle tříd.
- **Čas:** jedna realizace ≈ jeden orbitální fit; výchozí běh má asi 1300 realizací (3 šablony). **Pilot** spočítá 3 realizace a odhadne čas. Realizace se ukládají průběžně; opakované spuštění se stejným nastavením pokračuje, a když je vše hotové, jen přepočítá limity hvězd (např. po změně režimu chyb nebo po nových analýzách). Stejné semínko dá stejné výsledky.
- **Omezení:** šablony jsou přiblížení (skutečné mezery a rozdělení chyb se liší), šum je bílý (v korelovaném šumu bývá citlivost horší), výběr módů je bez ruční revize a společný fit více kadencí by byl o něco citlivější než nejlepší jednotlivá kadence. Ověř proto obecné limity simulací **citlivosti** na datech 2–3 konkrétních hvězd (Monte Carlo výše). Převod x₉₀ na minimální hmotnost průvodce potřebuje M₁ (Parametry z katalogů).

## Statistika vzorku

Karta **05 Výsledky → Statistika vzorku** (knihovna hvězd), tlačítko **Spočítat statistiku (nový běh)**. Čte hotové výsledky analýzy (`pm.csv`, `track.csv`, `reference.json`) a klasifikaci dvojhvězd; nic nefituje ani nestahuje. Výstupy v `prehled/statistika/behy/<čas>/` a kopie v `prehled/statistika/`: `statistika_modu.csv`, `statistika_hvezd.csv`, `statistika_casovych_skal.csv`, `souhrn.json` (nastavení, jednotky, souhrn) a `grafy/`.

- **Vzorky:** hlavní = třída D (bez průkazné detekce binarity), citlivost = D + C, „vše“ = přehled před vyloučením kandidátů (výběr podle PM může potlačit některé typy vlastní proměnnosti). U každého vzorku počty TIC, bez analýzy, dosud nevyhodnocených (třída N) a použitelných pro A a pro A i f. Hvězdy, o kterých se ještě nerozhodlo, nejsou v D – nejdřív je potřeba klasifikace (např. revize PM).
- **Po módech a kadencích:** amplitudy z PM při pevných frekvencích (stejná metoda napříč vzorkem): medián, P10, P90, **R_A = 100 (P90 − P10)/medián(A)** [%], F_var = √max(0, var A − ⟨σ_A²⟩)/⟨A⟩, „pod úrovní šumu“ (rozpětí ≤ 2,563·medián σ_A, tj. rozpětí P10–P90 čistého šumu). Frekvence z lokálních volných fitů TRACK: **Δf = P90(f) − P10(f)** [d⁻¹], **R_f = Δf/f_ref**; chybí-li TRACK, je frekvence „nevyhodnocena“ (nikdy „bez změny“). Orbitální multiplety FM se pro frekvence nepoužívají. df/dt váženou přímkou jen při ≥ 10 segmentech a ≥ 100 d, s formální chybou a χ²_red (bez přisouzení hvězdnému vývoji). Kde se frekvence mění, je pro srovnání i R_A z TRACK.
- **Testy konstantnosti** A a f proti váženému průměru: χ², stupně volnosti, formální p, Benjaminiho–Hochbergovo **q** v rodině všech testů dané veličiny (změna = q ≤ 0,05) a stabilita rozhodnutí po vynechání každého segmentu. Nízké amplitudy a segmenty bez detekce (A/σ < 3) se nevyřazují, jen počítají (aby nezmizela minima amplitudy).
- **Blízké píky:** vzdálenost nejbližší frekvence reference krát délka segmentu T: < 1/T, 1/T–2/T, ≥ 2/T (izolovaný mód). Hranice ověřuje simulace záznějů (graf `simulace_zaznezu.png`: dva módy s poměrem amplitud 0,2, PM fit jednou frekvencí).
- **Po hvězdách (každé TIC jednou):** primární kadence = nejvíc segmentů (při shodě kratší); ostatní kadence jen kontrolují rozpory (stejná frekvence ±0,002 d⁻¹, jiné rozhodnutí). Kategorie podle **dominantního módu** (největší amplituda v referenci – jeden test na hvězdu, srovnatelné mezi hvězdami s různým počtem módů) i podle libovolného módu; u hvězdy počet testovaných módů, S/N dominantního módu, kadence, délka základny a počet segmentů. Četnosti změn A / f / obou / žádné s 95% Wilsonovými intervaly; čtyřcestné rozdělení jen tam, kde jsou vyhodnotitelné obě veličiny.
- **Časové škály:** dvojice nepřekrývajících se segmentů téhož módu a kadence, |A_i − A_j|/medián(A) a |f_i − f_j| [d⁻¹] podle odstupu 10–30 d, 30–100 d, 100–365 d, 1–2, 2–4 roky a víc. Agregace nejdřív po módech, pak po hvězdách (mediány), počet TIC v intervalu, 95% interval bootstrapem po hvězdách a odhad šumu 0,6745·√(σ_i² + σ_j²) stejnou agregací.
- **Grafy:** rozdělení R_A a R_f, vztah R_A–R_f, časové škály, dominantní vs. ostatní módy, vliv blízkých píků, simulace záznějů a – jsou-li katalogové údaje (Parametry z katalogů, zatím jen pro hvězdy s orbitou) – HR diagram a vztahy k log g a pulsační konstantě Q = P·√(ρ/ρ☉) (ρ = M/R³ z TIC).

Ověřeno na syntetickém projektu (stálá hvězda, trend amplitudy, drift frekvence s df/dt v mezích chyby, chybějící TRACK, hvězda ve dvou kadencích, vzorky a počty) a během aplikace na syntetické hvězdě. Na skutečných datech zatím neověřeno.

## Kde jsou soubory ve starších projektech

```
Moje_data/
├── TIC_…/                      stažená data (sdílená všemi výsledky)
├── analyza_usporna/            výsledky pro celý projekt
└── vysledky_vyberu/
    ├── TIC_260353074/          výsledky pro jednu vybranou hvězdu
    └── seznam_25_hvezd_…/      výsledky pro seznam z TXT
          (uvnitř: analýza pulsací, PM_grafy/revize…, orbitalni_fity_spolecne = ruční fity,
           orbitalni_fity_automaticke = automatické fity)
```

Cesty není potřeba znát: na kartě **Cíle a data** jsou tlačítka **Otevřít složku** (stažená data, výsledky výběru) a na stránce **Výsledky** se vybírá z pojmenovaného seznamu, např. „Automatické fity – TIC 260353074“. Výsledky výběrů spočtené ve starší verzi (skrytá složka `.tess_studio_vybery`) aplikace dál najde.

Při dočasném výpadku archivu MAST („Request failed…“) zkusí stahování každý dotaz znovu (po 15 s, 1 min a 3 min); automatický režim se bez stažených dat zastaví se srozumitelnou zprávou.

## Proměnnost pulsací

Graf `pm_evolution.png` má u každého módu tři panely: časové zpoždění, amplitudu a **spektrum okolí frekvence** (šedě data, oranžově rezidua po odečtení všech módů; pás = rozlišení 1/T). Symetrické postranní píky ve vzdálenosti 1/P u všech módů ukazují dvojhvězdu, jednostranný pík nevyřešený blízký mód (zázněj).

Tlačítko **Charakterizovat proměnnost** (stránka Analýza pulsací; v automatickém režimu se spustí samo) změří u každého módu změny amplitudy a fáze, jejich periodu a vazbu a nejsilnější zbytek ve spektru okolí, a předběžně je pojmenuje: *společné zpoždění módů (dvojhvězda?)*, *zázněj*, *periodická modulace amplitudy*, *periodická změna fáze jen tohoto módu*, *společná změna amplitudy (přístroj/kontaminace?)*, *trend*, *nepravidelná změna*, *stabilní*, *málo dat*. Výstupy: `promennost/charakteristiky_modu.csv`, `promennost/charakteristiky_skupin.csv` a graf `graphs/promennost.png` (komplexní amplituda segmentů: oblouk = změna fáze, paprsek = změna amplitudy, smyčka = zázněj). Štítky jsou pracovní pravidla ověřená na syntetických hvězdách, ne kalibrované pravděpodobnosti.

## Automatický režim

V knihovně hvězd tlačítko **Udělat vše automaticky** na stránce Hvězdy (u starších projektů **Spustit automatický režim** na kartě Cíle a data) projde bez obsluhy všechny kroky: stažení a segmentace → analýza pulsací → automatické třídění → orbitální fit → galerie výsledků. Použije nastavení stažení z téže karty a nastavení z karty Analýza pulsací. Ruční revizi nahrazuje automatické třídění (`trideni_pm_kompaktni.py`): do fitu jdou dvojice TIC/kadence z kategorie *Navržené* se skupinou módů, jejichž časová zpoždění se shodují. Jde o transparentní pracovní pravidla, ne o potvrzení dvojhvězdy, proto se návrhy ukládají zvlášť (knihovna: `prehled/revize_automaticka`; starší projekty: `PM_grafy/revize_automaticka`, `orbitalni_fity_automaticke`) a ruční revize se nemění. V knihovně jde orbita do `orbita/` hvězdy (starší orbita se archivuje). Když třídění nenajde žádného kandidáta, automatika skončí po třídění se srozumitelnou zprávou. Opakované spuštění naváže na hotovou analýzu.

## Graf orbitálního fitu

Pravý dolní panel ukazuje LS periodogram časových zpoždění v orbitální frekvenci [d⁻¹] (rovnoměrná mřížka); horní osa ukazuje odpovídající periodu ve dnech a svislá čára nejlepší orbitu.

## Vlastní okno

TauFit je samostatný program s vlastním oknem; žádný prohlížeč se neotevírá. Okno zobrazuje vestavěná komponenta: ve Windows WebView2 (součást Windows 10/11), na Linuxu přibalené Qt WebEngine. **Zavřením okna se TauFit ukončí**; když běží výpočet, okno se nejdřív zeptá, výpočet se pak korektně zastaví a rozpracovaný stav zůstane uložený. Soubory (CSV, PNG, JSON) se ukládají přes běžné okno „Uložit jako“.

Kdyby vlastní okno na nějakém počítači nešlo otevřít (např. velmi starý systém), TauFit to pozná předem a použije náhradu: okno aplikace v Edge/Chrome, případně běžnou kartu prohlížeče. Volba ručně: `TAUFIT_WINDOW=app` (okno v prohlížeči), `TAUFIT_WINDOW=browser` nebo `taufit.py --browser` (karta). Kontrola okna: `TAUFIT_WINDOW_SELFTEST=1 taufit.py` otevře okno, ověří rozhraní a zavře se.

## Instalace ve Windows

Stáhni `TauFit_Setup.exe` a spusť ho. Windows může zobrazit upozornění SmartScreen („Neznámý vydavatel“), protože instalátor není podepsaný certifikátem – zvol *Další informace → Přesto spustit*. Přenosná verze: rozbal `TauFit_Windows_portable.zip` a spusť `TauFit.cmd`.

Linux: stáhni `TauFit-x86_64.AppImage`, povol spouštění (vlastnosti souboru nebo `chmod +x`) a spusť; při prvním spuštění se přidá do nabídky aplikací. Bez FUSE použij `TauFit-linux-x86_64.tar.gz` a `./taufit/install.sh` (odinstalace `~/.local/share/taufit/install.sh --remove`).

Sestavení instalátoru: nahraj projekt na GitHub; workflow `.github/workflows/release.yml` sestaví a otestuje verzi pro Windows i Linux (záložka Actions); po vytvoření značky `v…` je zveřejní na stránce Releases. Lokálně ve Windows: `packaging\windows\build.ps1 -Installer` (potřebuje Python 3.12 a Inno Setup 6).

Testy: `python tests/check_preparation.py`, `python tests/check_server.py`, `python tests/check_kepler.py` (syntetická dvojhvězda: stažení TESS+Kepler, segmentace, PM se super-Nyquistovým módem a orbitální fit), `node tests/check_frontend.cjs`.

## Spuštění

1. Rozbal ZIP do samostatné složky. Stávající skripty ani výsledky není potřeba měnit nebo přenášet.
2. V rozbalené složce spusť python3 taufit.py nebo bash spustit.sh. Případně otevři terminál a zadej absolutní cestu k souboru taufit.py. Funguje i z jiného pracovního adresáře.
3. Nech terminál běžet a otevři adresu, kterou vypíše (obvykle http://127.0.0.1:8765/). Ctrl+C aplikaci zavře a požádá běžící úlohy o korektní zastavení.

Pro rozhraní, běžnou ruční revizi a prohlížení souborů stačí Python 3.10+ ze systému. Pro výpočty můžeš spustit Studio ve stejném prostředí, kde už běží tvoje skripty. Pro nové prostředí (v terminálu otevřeném v rozbalené složce):

~~~bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python taufit.py
~~~

Lightkurve potřebuješ pro stažení z MAST. Zobrazení grafik, existujících orbit a ručního výběru funguje offline. Pokračování staršího LS běhu vyžaduje shodné verze NumPy, SciPy a Astropy podle jeho run.json; nové prostředí může mít jiné verze. V takovém případě použij staré prostředí, nebo pro nový výpočet nastav jinou složku. Pouhé otevření výstupů tím omezené není.

## TIC nebo TXT

Na kartě **Cíle a data** napiš např. 260353074 a potvrď výběr, nebo klikni na **Seznam z TXT** a vyber soubor. Lze také vložit text. TXT má mít jedno číslo na řádek, případně předponu „TIC “ nebo „TIC_“. Duplicitní TIC, prázdné řádky a komentáře za # aplikace přeskočí. Výběr se pamatuje zvlášť pro každý projekt.

- **Cíle a data:** Vybrané TIC můžeš stáhnout z TESS a rozdělit na segmenty; alternativou je samostatný dotaz na dostupnost. U již stažených dat přejdi přímo na analýzu.
- **Analýza:** Ověř vstupy, zvol PM/FM/TRACK a spusť výpočet. Pro aktivní výběr používá aplikace oddělený výstup v .tess_studio_vybery a run.json. Stejný výběr může pokračovat stejně jako předchozí verze. Zdrojová měření má každá kadence samostatně.
- **Ruční revize:** Vyber původní PM výsledky projektu nebo PM z aktuální analýzy. Zobrazí se jen vybraná TIC. K/P/B, výběr módů a poznámky se ukládají do SQLite stejně jako ve staré revizi. Prázdný výběr módů znamená všechny dostupné; zařazení do CSV dále závisí na požadavcích revize na podklady a módy. Automatické návrhy jsou volitelné. Ruční revize původního projektu zachovává rozhodnutí pro ostatní TIC; stažené celé CSV obsahuje všechny schválené objekty.
- **Orbitální fit:** Standardně bere jen ručně schválené řádky pro zvolená TIC včetně jejich kadencí a módů. Pro ověření lze výslovně vybrat jeden TIC a módy. Je možné fitovat kadence odděleně nebo zkusit společný fit stejné hvězdy. Společný fit standardně nepoužije překrývající se delší PM segmenty. Výběry mají vlastní souhrn, aby se hlavní nepřepsal kontrolním fitem.
- **Výsledky:** Otevři graf, prohlédni parametry a formální chyby, kontrolu módů a možné alternativní periody. Lze stáhnout uložené tabulky, otevřít podrobnější JSON nebo vytvořit HTML přehled pro stejnou složku s obrázky. Katalogy MAST TIC a volitelně Gaia doplní katalogové údaje; odhad minimální hmotnosti průvodce závisí na použité hmotnosti pulsující hvězdy.
- **Celý existující projekt:** Zruší filtr TIC. Nabídne dosavadní PM podklady i orbity. Výpočet bez filtru se spouští jen po výslovném potvrzení. Pro stahování musí být zadaný konkrétní seznam.

## JIH a SEVER

Předvolby JIH a SEVER se vytvoří jen tehdy, když je připojený původní disk /media/vasek/Extreme Pro/diplomka/diplomka_nove_sesiti (nebo je zadán přes --disk); jinak aplikace začne průvodcem nového projektu. Pokud se cesta změnila, otevři **Nastavení projektu** a zkontroluj složku dat, kořen PM podkladů, složku se svou revizí a složku s orbitami. Použij **Vytvořit nový projekt** pro samostatný nový vzorek. Tlačítko **Odvodit cesty ze složky dat** vyplní úsporné výchozí cesty a je určené především pro nový projekt.

U JIHu se použije tess_ls_batch_run a v ruční revizi PM_grafy/revize_sjednocena, případně existující revize bez sjednocení. U SEVERu je výchozí analyza_usporna. Pokud máš vlastní --out, zadej stejnou výstupní složku. Nepouštěj současně starou a novou revizi do stejné revize.sqlite3.

Uložené výsledky a kontrolní body zůstávají na disku. Studio má jednu výpočetní úlohu a jednu ruční revizi; zavřením samotné karty prohlížeče se úloha nezastaví. V **Průběhu úloh** lze číst log, skutečný spuštěný příkaz a zastavit úlohu. Ke spojení se používá místní adresa 127.0.0.1. Na internet se přistupuje při stažení TESS nebo doplnění katalogů.

## Soubory a ověření

Složka engines obsahuje použité verze výpočetních skriptů. Notebooky jsou načtené jako výpočetní moduly a dostávají nastavení z formuláře. Analýza i výběr používají stejné formáty dat; doplněné přepínače slouží k omezení práce na aktivní TIC. TauFit nevyžaduje veřejný web ani účet.

Oběžná křivka je model a stav „hotovo“ znamená dokončený výpočet. Před interpretací zkontroluj shodu více dobře oddělených módů, rezidua, alternativní periody a časové pokrytí. Analýza sama zázněje vždy nevyloučí.

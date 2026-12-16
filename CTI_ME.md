# TauFit

Místní aplikace pro δ Scuti: TIC/KIC nebo seznam → TESS a Kepler → Lomb–Scargle / PM / FM / TRACK → ruční výběr → Keplerův fit → výsledky. Běží ve Windows, na Linuxu i macOS v prohlížeči a využívá dosavadní skripty a jejich uložené výstupy.

## Novinky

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
